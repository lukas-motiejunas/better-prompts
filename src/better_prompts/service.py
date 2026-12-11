"""One pass of the core loop: store the source and answers, call the engine, keep a revision.

RULES (tests/test_service.py):
- Fast = exactly one engine call. Deep = the rewrite plus a faithfulness audit of the new
  draft against the source (two calls). A failed audit keeps the revision and records why;
  a failed rewrite creates no revision.
- Answers may only target questions of the latest revision. An unanswered low-stakes
  question takes its default (the UI shows it pre-selected). An unanswered high-stakes one
  is never guessed: it is simply not sent, so the model keeps the point open.
- Every answer given so far in the session is sent with each pass (latest answer wins).
- A cancelled pass (running.Cancelled, raised when the owner cancels) creates no revision.
  It is stored as a cancellation, with the calls that had already finished (they cost
  money), and the exception propagates. A failed Deep audit's EngineError handler does not
  catch it: a pass cancelled during its audit keeps no revision either.
- The draft goes to the engine only as data: `previous_draft` to revise, or the audited
  `draft`. It is never sent as an instruction or as the source.

THE OPTIONAL VOICE REWRITE (tests/test_rewrite_service.py):
- Opt-in only: `propose_rewrite` runs when the owner asks, never from `run_pass`.
- A proposal is not a revision. It stores the model's draft split into hunks, each with its
  meaning-gate reasons (meaning.py). Deep mode also asks Claude to judge the hunks the gate
  let through; a "changed" verdict, or a missing one, blocks that hunk too.
- A cancelled proposal stores no rewrite, only a cancellation (kind 'rewrite').
- `apply_rewrite` builds ONE new revision from the accepted hunks only, carrying over the
  base revision's unanswered questions. It refuses blocked
  or unknown hunks, an empty choice, a second application, and a base that is no longer
  the latest revision. It makes no CLI call.
"""

from __future__ import annotations

import time
from dataclasses import asdict

from .engine import Engine
from .hunks import align, apply_hunks, hunks_of
from .meaning import meaning_check
from .models import (
    Answer, AuditRequest, CallStats, EngineError, Guidance, MeaningAuditRequest, PassRequest, Question,
    RewriteRequest,
)
from .running import CallControl, Cancelled
from .store import Store
from .tells import lint

MODES = ("fast", "deep")


def run_pass(
    store: Store,
    engine: Engine,
    *,
    session_id: int,
    source: str,
    guidance: Guidance,
    instruction: str,
    mode: str,
    answers: dict[int, str],
    control: CallControl | None = None,
) -> int:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not source.strip():
        raise ValueError("The source is empty: paste or type the text to clean up first.")
    if not store.session_exists(session_id):
        raise LookupError(f"no session {session_id}")

    latest = store.latest_revision(session_id)
    latest_questions = latest["questions"] if latest else []
    open_ids = {q["id"] for q in latest_questions}
    stale = [qid for qid in answers if qid not in open_ids]
    if stale:
        raise ValueError(f"questions {stale} do not belong to the latest revision")

    for qid, value in answers.items():
        if str(value).strip():
            store.set_answer(qid, str(value).strip())
    for q in latest_questions:
        if q["id"] not in answers and q["answer"] is None and q["stakes"] == "low" and q["default"]:
            store.set_answer(q["id"], q["default"])

    settings = store.get_settings()
    model, effort = settings[f"{mode}_model"], settings[f"{mode}_effort"]
    source_id = store.add_source(session_id, source)
    calls: list[CallStats] = []
    audit = audit_error = None
    with _recording_a_cancel(store, control, calls, session_id=session_id, kind="pass", mode=mode,
                             instruction=instruction, source_id=source_id, revision_id=None):
        result = engine.run_pass(
            PassRequest(
                source=source,
                guidance=guidance,
                model=model,
                effort=effort,
                instruction=instruction,
                previous_draft=latest["draft"] if latest else None,
                answers=tuple(Answer(q, a) for q, a in store.answered_questions(session_id)),
            ),
            control=control,
        )
        calls.append(result.stats)
        if mode == "deep":
            try:
                a = engine.run_audit(AuditRequest(source=source, draft=result.draft, model=model, effort=effort),
                                     control=control)
                audit = {"summary": a.summary, "items": [asdict(i) for i in a.items]}
                calls.append(a.stats)
            except EngineError as e:  # running.Cancelled is not an EngineError: it is not swallowed here
                audit_error = str(e)

    return store.add_revision(
        session_id=session_id,
        source_id=source_id,
        draft=result.draft,
        changes=result.changes,
        guidance=guidance.to_dict(),
        instruction=instruction,
        mode=mode,
        kind="pass",
        parent_id=latest["id"] if latest else None,
        questions=result.questions,
        calls=calls,
        audit=audit,
        audit_error=audit_error,
    )


class _recording_a_cancel:
    """Around a run's engine calls: if the owner cancels, store the cancellation (with the
    calls that had finished, as they cost money) and let `Cancelled` propagate."""

    def __init__(self, store: Store, control: CallControl | None, calls: list[CallStats], **record):
        self.store, self.control, self.calls, self.record = store, control, calls, record

    def __enter__(self):
        self.started = time.perf_counter()

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and issubclass(exc_type, Cancelled):
            self.store.add_cancellation(
                **self.record, calls=self.calls, wall_ms=int((time.perf_counter() - self.started) * 1000),
                killed_pids=list(self.control.killed) if self.control else [],
            )
        return False


def restore_revision(store: Store, revision_id: int) -> int:
    """Make an old draft current again by copying it into a NEW revision (nothing is replaced)."""
    rev = store.get_revision(revision_id)
    if not rev:
        raise LookupError(f"no revision {revision_id}")
    return store.add_revision(
        session_id=rev["session_id"],
        source_id=rev["source_id"],
        draft=rev["draft"],
        changes=[f"Restored revision {rev['number']}."],
        guidance=rev["guidance"],
        instruction="",
        mode=None,
        kind="restore",
        parent_id=rev["id"],
        questions=[],
        calls=[],
    )


# --- the optional voice rewrite --------------------------------------------------------------


def _latest_or_refuse(store: Store, revision_id: int) -> dict:
    rev = store.get_revision(revision_id)
    if not rev:
        raise LookupError(f"no revision {revision_id}")
    latest = store.latest_revision(rev["session_id"])
    if latest["id"] != rev["id"]:
        raise ValueError(
            f"Revision {rev['number']} is not the latest revision; rewrite the latest one (r{latest['number']})."
        )
    return rev


def propose_rewrite(store: Store, engine: Engine, *, revision_id: int, mode: str, instruction: str,
                    control: CallControl | None = None) -> int:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    rev = _latest_or_refuse(store, revision_id)
    settings = store.get_settings()
    model, effort = settings[f"{mode}_model"], settings[f"{mode}_effort"]
    tells = [t.to_dict() for t in lint(rev["draft"])]
    calls: list[CallStats] = []
    with _recording_a_cancel(store, control, calls, session_id=rev["session_id"], kind="rewrite", mode=mode,
                             instruction=instruction, source_id=None, revision_id=rev["id"]):
        return _propose(store, engine, rev, mode, instruction, model, effort, tells, calls, control)


def _propose(store, engine, rev, mode, instruction, model, effort, tells, calls, control) -> int:
    result = engine.run_rewrite(
        RewriteRequest(draft=rev["draft"], tells=tuple(tells), model=model, effort=effort, instruction=instruction),
        control=control,
    )
    calls.append(result.stats)

    pieces = align(rev["draft"], result.draft)
    hunks = hunks_of(pieces)
    names_context = rev["draft"] + "\n" + result.draft
    for h in hunks:
        h["blocked"] = meaning_check(h["before"], h["after"], context=names_context)

    audit = audit_error = None
    if mode == "deep":
        open_hunks = [h for h in hunks if not h["blocked"]]
        if not open_hunks:
            audit = {"summary": "No hunk passed the deterministic checks, so no audit call was made."}
        else:
            try:
                a = engine.run_meaning_audit(MeaningAuditRequest(
                    hunks=tuple({"id": h["id"], "before": h["before"], "after": h["after"]} for h in open_hunks),
                    model=model, effort=effort,
                ), control=control)
                calls.append(a.stats)
                verdicts = {v.hunk: v for v in a.verdicts}
                for h in open_hunks:
                    v = verdicts.get(h["id"])
                    if v is None:
                        h["blocked"].append({"check": "audit", "why": "The meaning audit gave no verdict for this hunk."})
                    elif not v.same:
                        h["blocked"].append({"check": "audit", "why": f"Claude audit: {v.reason or 'the meaning changed.'}"})
                    else:
                        h["audit"] = v.reason or "same meaning"
                audit = {"summary": a.summary}
            except EngineError as e:  # not running.Cancelled: that propagates
                # ASSUMED: a failed audit does not block the hunks (the gate still has); the
                # page shows the failure next to them, and the owner can run Deep again.
                audit_error = str(e)

    return store.add_rewrite(
        revision_id=rev["id"], mode=mode, instruction=instruction, tells=tells, proposed=result.draft,
        changes=result.changes, pieces=pieces, calls=calls, audit=audit, audit_error=audit_error,
    )


def _ids(xs) -> str:
    return ", ".join(map(str, xs)) or "none"


def apply_rewrite(store: Store, rewrite_id: int, *, accepted: list[int]) -> int:
    rw = store.get_rewrite(rewrite_id)
    if not rw:
        raise LookupError(f"no rewrite {rewrite_id}")
    if rw["applied"]:
        raise ValueError("This rewrite was already applied (as a new revision).")
    base = _latest_or_refuse(store, rw["revision_id"])
    hunks = {h["id"]: h for h in hunks_of(rw["pieces"])}
    chosen = set(accepted)
    for hid in sorted(chosen):
        if hid not in hunks:
            raise ValueError(f"no hunk {hid} in this rewrite")
        if hunks[hid]["blocked"]:
            raise ValueError(f"hunk {hid} is blocked: {hunks[hid]['blocked'][0]['why']}")
    if not chosen:
        raise ValueError("Accept at least one hunk; with none accepted the draft would not change.")

    blocked = [i for i, h in hunks.items() if h["blocked"]]
    rejected = [i for i in hunks if i not in chosen and i not in blocked]
    changes = [
        f"Rewrite for voice (proposal {rw['id']}, {rw['mode']}): accepted {len(chosen)} of {len(hunks)} hunks "
        f"({_ids(sorted(chosen))}).",
        f"Rejected by you: {_ids(rejected)}. Blocked by the meaning check: {_ids(blocked)}.",
    ]
    return store.apply_rewrite(rw["id"], accepted=sorted(chosen), revision=dict(
        session_id=base["session_id"], source_id=base["source_id"],
        draft=apply_hunks(rw["pieces"], chosen), changes=changes, guidance=base["guidance"],
        instruction=rw["instruction"], mode=rw["mode"], kind="rewrite", parent_id=base["id"],
        # Open questions stay open: a voice rewrite answers none of them.
        questions=[Question(text=q["text"], options=q["options"], default=q["default"], stakes=q["stakes"],
                            why=q["why"]) for q in base["questions"] if q["answer"] is None],
        calls=[],
    ))

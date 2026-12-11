"""One pass of the core loop: store the source and answers, call the engine, keep a revision.

RULES (tests/test_service.py):
- Fast = exactly one engine call. Deep = the rewrite plus a faithfulness audit of the new
  draft against the source (two calls). A failed audit keeps the revision and records why;
  a failed rewrite creates no revision.
- Answers may only target questions of the latest revision. An unanswered low-stakes
  question takes its default (the UI shows it pre-selected). An unanswered high-stakes one
  is never guessed: it is simply not sent, so the model keeps the point open.
- Every answer given so far in the session is sent with each pass (latest answer wins).
- The draft goes to the engine only as data: `previous_draft` to revise, or the audited
  `draft`. It is never sent as an instruction or as the source.
"""

from __future__ import annotations

from dataclasses import asdict

from .engine import Engine
from .models import Answer, AuditRequest, EngineError, Guidance, PassRequest
from .store import Store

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
    result = engine.run_pass(
        PassRequest(
            source=source,
            guidance=guidance,
            model=model,
            effort=effort,
            instruction=instruction,
            previous_draft=latest["draft"] if latest else None,
            answers=tuple(Answer(q, a) for q, a in store.answered_questions(session_id)),
        )
    )
    calls = [result.stats]
    audit = audit_error = None
    if mode == "deep":
        try:
            a = engine.run_audit(AuditRequest(source=source, draft=result.draft, model=model, effort=effort))
            audit = {"summary": a.summary, "items": [asdict(i) for i in a.items]}
            calls.append(a.stats)
        except EngineError as e:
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

"""SQLite storage for sessions, sources, revisions, questions, answers, CLI calls and settings.

AXIOM: sources, revisions, questions, calls, rewrites, rewrite_applications and
cancellations are append-only, and so is session_events: a delete or restore of a session
is an event, and a session is deleted while its latest event is a delete (soft delete). Triggers make the
database ABORT any UPDATE or DELETE on them, so the source is never overwritten and every
revision is kept even if application code someday tries otherwise. Only `answers`
(the owner may change an answer), `settings` and session titles are mutable.

One connection guarded by a lock: FastAPI runs sync endpoints in a thread pool, and this
app has one user, so a single serialized connection is the simple, correct choice.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import CallStats, Question

APPEND_ONLY = ("sources", "revisions", "questions", "calls", "rewrites", "rewrite_applications",
               "cancellations", "session_events")
# A deleted session can be restored for this long. After it, it stays hidden for good, but
# its rows are NOT erased: every table holding its content is append-only (CLAUDE.md).
RESTORE_WINDOW = timedelta(days=7)
TITLE_MAX = 120

DEFAULT_SETTINGS = {
    "fast_model": "haiku",
    "fast_effort": "low",
    "deep_model": "opus",  # ASSUMED: opus over sonnet; Deep is opt-in, so quality wins
    "deep_effort": "high",
}
# From `claude --help` (2.1.345): --effort <level> (low, medium, high, xhigh, max)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# A model is an alias or a full name. It must not start with "-", or it would read as a flag.
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\]]*$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    number INTEGER NOT NULL,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    parent_id INTEGER REFERENCES revisions(id),
    kind TEXT NOT NULL,              -- 'pass' | 'restore' | 'rewrite'
    mode TEXT,                       -- 'fast' | 'deep' | NULL for restore
    draft TEXT NOT NULL,
    changes_json TEXT NOT NULL,
    guidance_json TEXT NOT NULL,
    instruction TEXT NOT NULL,
    audit_json TEXT,                 -- Deep only
    audit_error TEXT,                -- Deep only, when the audit call failed
    created_at TEXT NOT NULL,
    UNIQUE (session_id, number)
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    options_json TEXT NOT NULL,
    default_option TEXT,
    stakes TEXT NOT NULL,
    why TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS answers (
    question_id INTEGER PRIMARY KEY REFERENCES questions(id),
    value TEXT NOT NULL,
    answered_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    kind TEXT NOT NULL,
    model TEXT NOT NULL,
    effort TEXT NOT NULL,
    wall_ms INTEGER NOT NULL,
    cli_duration_ms INTEGER,
    cost_usd REAL,
    usage_json TEXT NOT NULL
);
-- A voice rewrite PROPOSAL for one revision. It is not a revision: it holds every hunk
-- with its meaning-check result, and the CLI calls (and their cost) it took.
CREATE TABLE IF NOT EXISTS rewrites (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES revisions(id),  -- the draft that was rewritten
    mode TEXT NOT NULL,              -- 'fast' | 'deep' (deep adds the meaning audit)
    instruction TEXT NOT NULL,
    tells_json TEXT NOT NULL,
    proposed TEXT NOT NULL,          -- the model's whole draft, as returned
    changes_json TEXT NOT NULL,
    pieces_json TEXT NOT NULL,       -- hunks.align() output; each hunk has `blocked` reasons
    calls_json TEXT NOT NULL,
    audit_json TEXT,
    audit_error TEXT,
    created_at TEXT NOT NULL
);
-- The user's per-hunk decision. The primary key makes a proposal applicable once.
CREATE TABLE IF NOT EXISTS rewrite_applications (
    rewrite_id INTEGER PRIMARY KEY REFERENCES rewrites(id),
    revision_id INTEGER NOT NULL REFERENCES revisions(id),  -- the revision it produced
    accepted_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
-- A pass or voice rewrite the owner cancelled. It made no revision and no proposal; the
-- calls that had FINISHED before the cancel (a Deep rewrite before its audit) cost money and
-- are kept here. The killed call's own cost is unknown: the CLI died before reporting it.
CREATE TABLE IF NOT EXISTS cancellations (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    kind TEXT NOT NULL,              -- 'pass' | 'rewrite'
    mode TEXT NOT NULL,              -- 'fast' | 'deep'
    instruction TEXT NOT NULL,
    source_id INTEGER REFERENCES sources(id),       -- a pass: the source it was sent
    revision_id INTEGER REFERENCES revisions(id),   -- a rewrite: the draft it was rewriting
    killed_pids_json TEXT NOT NULL,  -- the CLI process(es) stopped, by exact PID
    calls_json TEXT NOT NULL,
    wall_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
-- Soft delete: a session's latest event decides whether it is deleted. Nothing is erased.
CREATE TABLE IF NOT EXISTS session_events (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    action TEXT NOT NULL CHECK (action IN ('delete', 'restore')),
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _calls_json(calls: list[CallStats]) -> str:
    return json.dumps([
        {"kind": c.kind, "model": c.model, "effort": c.effort, "wall_ms": c.wall_ms,
         "cli_duration_ms": c.cli_duration_ms, "cost_usd": c.cost_usd, "usage": c.usage}
        for c in calls
    ])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# The latest delete/restore event per session.
_LATEST_EVENT = """(SELECT e.action FROM session_events e WHERE e.session_id = s.id ORDER BY e.id DESC LIMIT 1)"""


class Store:
    def __init__(self, path: str | Path, *, clock=None):
        # `clock` returns an aware datetime; injected by tests of the 7-day restore window.
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.executescript(_SCHEMA)
            for table in APPEND_ONLY:
                for op in ("UPDATE", "DELETE"):
                    self._db.execute(
                        f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table} "
                        f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
                    )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- sessions ---------------------------------------------------------------------

    def create_session(self, title: str = "") -> int:
        with self._lock, self._db:
            cur = self._db.execute("INSERT INTO sessions (title, created_at) VALUES (?, ?)", (title, _now()))
            return cur.lastrowid

    def _session_rows(self, where: str, args: tuple = ()) -> list[dict]:
        """Sessions for the picker or the deleted list. A session without a title is named by
        the first line of its source (`named` says whether the owner gave it a name)."""
        with self._lock:
            rows = self._db.execute(
                f"""SELECT s.id, s.title, s.created_at, {_LATEST_EVENT} AS latest_event,
                          (SELECT e.at FROM session_events e WHERE e.session_id = s.id
                             AND e.action = 'delete' ORDER BY e.id DESC LIMIT 1) AS deleted_at,
                          (SELECT text FROM sources WHERE session_id = s.id ORDER BY id LIMIT 1) AS first_source,
                          (SELECT COUNT(*) FROM revisions WHERE session_id = s.id) AS revisions
                   FROM sessions s WHERE {where} ORDER BY s.id DESC""",
                args,
            ).fetchall()
        out = []
        for r in rows:
            auto = next((ln.strip() for ln in (r["first_source"] or "").splitlines() if ln.strip()), "Untitled")
            title = r["title"] or auto
            out.append({"id": r["id"], "title": title[:60], "auto_title": auto[:60], "named": bool(r["title"]),
                        "created_at": r["created_at"], "revisions": r["revisions"],
                        "deleted": r["latest_event"] == "delete", "deleted_at": r["deleted_at"]})
        return out

    def list_sessions(self) -> list[dict]:
        """The sessions that are not deleted, newest first."""
        return [s for s in self._session_rows("1") if not s["deleted"]]

    def list_deleted_sessions(self) -> list[dict]:
        """Deleted sessions that can still be restored (within RESTORE_WINDOW), newest first."""
        out = []
        for s in self._session_rows("1"):
            if s["deleted"]:
                until = datetime.fromisoformat(s["deleted_at"]) + RESTORE_WINDOW
                if self._clock() <= until:
                    out.append(s | {"restorable_until": until.isoformat(timespec="seconds")})
        return out

    def get_session(self, session_id: int) -> dict | None:
        rows = self._session_rows("s.id = ?", (session_id,))
        if not rows:
            return None
        with self._lock:
            raw = self._db.execute("SELECT title FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return rows[0] | {"title": raw["title"] or rows[0]["title"], "custom_title": raw["title"]}

    def session_exists(self, session_id: int) -> bool:
        """True for a session that exists and is not deleted."""
        s = self.get_session(session_id)
        return s is not None and not s["deleted"]

    def rename_session(self, session_id: int, title) -> None:
        """'' (or only spaces) clears the name: the picker shows the first source line again."""
        if not isinstance(title, str):
            raise ValueError("The name must be text.")
        title = " ".join(title.split())
        if len(title) > TITLE_MAX:
            raise ValueError(f"The name is longer than {TITLE_MAX} characters.")
        if not self.session_exists(session_id):
            raise LookupError(f"no session {session_id}")
        with self._lock, self._db:
            self._db.execute("UPDATE sessions SET title = ? WHERE id = ?", (title, session_id))

    def delete_session(self, session_id: int) -> str:
        """Soft delete. Returns the moment until which it can be restored (ISO 8601, UTC)."""
        s = self.get_session(session_id)
        if s is None:
            raise LookupError(f"no session {session_id}")
        if s["deleted"]:
            raise ValueError("This session is already deleted.")
        now = self._clock()
        self._event(session_id, "delete", now)
        return (now + RESTORE_WINDOW).isoformat(timespec="seconds")

    def restore_session(self, session_id: int) -> None:
        s = self.get_session(session_id)
        if s is None:
            raise LookupError(f"no session {session_id}")
        if not s["deleted"]:
            raise ValueError("This session is not deleted.")
        if self._clock() > datetime.fromisoformat(s["deleted_at"]) + RESTORE_WINDOW:
            raise ValueError("This session was deleted more than 7 days ago and can no longer be restored.")
        self._event(session_id, "restore", self._clock())

    def _event(self, session_id: int, action: str, at: datetime) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO session_events (session_id, action, at) VALUES (?, ?, ?)",
                             (session_id, action, at.isoformat(timespec="seconds")))

    def session_cost(self, session_id: int) -> float:
        """Every CLI call of the session: passes and audits, plus voice rewrite proposals
        (applied or not; the call cost money either way)."""
        with self._lock:
            row = self._db.execute(
                """SELECT COALESCE(SUM(c.cost_usd), 0) FROM calls c
                   JOIN revisions r ON r.id = c.revision_id WHERE r.session_id = ?""",
                (session_id,),
            ).fetchone()
            rewrites = self._db.execute(
                """SELECT w.calls_json FROM rewrites w
                   JOIN revisions r ON r.id = w.revision_id WHERE r.session_id = ?""",
                (session_id,),
            ).fetchall()
            cancelled = self._db.execute(
                "SELECT calls_json FROM cancellations WHERE session_id = ?", (session_id,)
            ).fetchall()
        extra = sum(c.get("cost_usd") or 0 for w in [*rewrites, *cancelled] for c in json.loads(w["calls_json"]))
        return float(row[0]) + extra

    # --- sources ----------------------------------------------------------------------

    def add_source(self, session_id: int, text: str) -> int:
        """Return the id of the latest source if `text` is identical, else append a new row."""
        with self._lock, self._db:
            latest = self._db.execute(
                "SELECT id, text FROM sources WHERE session_id = ? ORDER BY id DESC LIMIT 1", (session_id,)
            ).fetchone()
            if latest and latest["text"] == text:
                return latest["id"]
            cur = self._db.execute(
                "INSERT INTO sources (session_id, text, created_at) VALUES (?, ?, ?)",
                (session_id, text, _now()),
            )
            return cur.lastrowid

    def get_source(self, source_id: int) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        return dict(r) if r else None

    def latest_source(self, session_id: int) -> dict | None:
        with self._lock:
            r = self._db.execute(
                "SELECT * FROM sources WHERE session_id = ? ORDER BY id DESC LIMIT 1", (session_id,)
            ).fetchone()
        return dict(r) if r else None

    # --- revisions --------------------------------------------------------------------

    def add_revision(
        self,
        *,
        session_id: int,
        source_id: int,
        draft: str,
        changes: list[str],
        guidance: dict,
        instruction: str,
        mode: str | None,
        kind: str,
        parent_id: int | None,
        questions: list[Question],
        calls: list[CallStats],
        audit: dict | None = None,
        audit_error: str | None = None,
    ) -> int:
        with self._lock, self._db:
            return self._insert_revision(
                session_id=session_id, source_id=source_id, draft=draft, changes=changes,
                guidance=guidance, instruction=instruction, mode=mode, kind=kind,
                parent_id=parent_id, questions=questions, calls=calls, audit=audit,
                audit_error=audit_error,
            )

    def _insert_revision(self, *, session_id, source_id, draft, changes, guidance, instruction, mode,
                         kind, parent_id, questions, calls, audit=None, audit_error=None) -> int:
        """The INSERTs of one revision. The caller holds the lock and the transaction."""
        number = self._db.execute(
            "SELECT COALESCE(MAX(number), 0) + 1 FROM revisions WHERE session_id = ?", (session_id,)
        ).fetchone()[0]
        rid = self._db.execute(
            """INSERT INTO revisions (session_id, number, source_id, parent_id, kind, mode, draft,
                   changes_json, guidance_json, instruction, audit_json, audit_error, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (session_id, number, source_id, parent_id, kind, mode, draft, json.dumps(changes),
             json.dumps(guidance), instruction, json.dumps(audit) if audit is not None else None,
             audit_error, _now()),
        ).lastrowid
        for i, q in enumerate(questions):
            self._db.execute(
                """INSERT INTO questions (revision_id, idx, text, options_json, default_option, stakes, why)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (rid, i, q.text, json.dumps(q.options), q.default, q.stakes, q.why),
            )
        for c in calls:
            self._db.execute(
                """INSERT INTO calls (revision_id, kind, model, effort, wall_ms, cli_duration_ms,
                       cost_usd, usage_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (rid, c.kind, c.model, c.effort, c.wall_ms, c.cli_duration_ms, c.cost_usd,
                 json.dumps(c.usage)),
            )
        return rid

    def list_revisions(self, session_id: int) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                """SELECT r.id, r.number, r.kind, r.mode, r.parent_id, r.created_at, r.instruction,
                          (SELECT SUM(cost_usd) FROM calls WHERE revision_id = r.id) AS cost_usd
                   FROM revisions r WHERE r.session_id = ? ORDER BY r.number""",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def latest_revision(self, session_id: int) -> dict | None:
        with self._lock:
            r = self._db.execute(
                "SELECT id FROM revisions WHERE session_id = ? ORDER BY number DESC LIMIT 1", (session_id,)
            ).fetchone()
        return self.get_revision(r["id"]) if r else None

    def get_revision(self, revision_id: int) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM revisions WHERE id = ?", (revision_id,)).fetchone()
            if not r:
                return None
            qs = self._db.execute(
                """SELECT q.*, a.value AS answer FROM questions q
                   LEFT JOIN answers a ON a.question_id = q.id
                   WHERE q.revision_id = ? ORDER BY q.idx""",
                (revision_id,),
            ).fetchall()
            calls = self._db.execute(
                "SELECT * FROM calls WHERE revision_id = ? ORDER BY id", (revision_id,)
            ).fetchall()
        rev = dict(r)
        rev["changes"] = json.loads(rev.pop("changes_json"))
        rev["guidance"] = json.loads(rev.pop("guidance_json"))
        audit_json = rev.pop("audit_json")
        rev["audit"] = json.loads(audit_json) if audit_json else None
        rev["questions"] = [
            {"id": q["id"], "text": q["text"], "options": json.loads(q["options_json"]),
             "default": q["default_option"], "stakes": q["stakes"], "why": q["why"], "answer": q["answer"]}
            for q in qs
        ]
        rev["calls"] = [
            {k: c[k] for k in ("kind", "model", "effort", "wall_ms", "cli_duration_ms", "cost_usd")}
            | {"usage": json.loads(c["usage_json"])}
            for c in calls
        ]
        costs = [c["cost_usd"] for c in rev["calls"] if c["cost_usd"] is not None]
        rev["cost_usd"] = sum(costs) if costs else None
        return rev

    # --- voice rewrite proposals ---------------------------------------------------------

    def add_rewrite(self, *, revision_id: int, mode: str, instruction: str, tells: list[dict],
                    proposed: str, changes: list[str], pieces: list[dict], calls: list[CallStats],
                    audit: dict | None, audit_error: str | None) -> int:
        calls_json = _calls_json(calls)
        with self._lock, self._db:
            return self._db.execute(
                """INSERT INTO rewrites (revision_id, mode, instruction, tells_json, proposed, changes_json,
                       pieces_json, calls_json, audit_json, audit_error, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (revision_id, mode, instruction, json.dumps(tells), proposed, json.dumps(changes),
                 json.dumps(pieces), calls_json, json.dumps(audit) if audit is not None else None,
                 audit_error, _now()),
            ).lastrowid

    def get_rewrite(self, rewrite_id: int) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM rewrites WHERE id = ?", (rewrite_id,)).fetchone()
            app = self._db.execute(
                "SELECT revision_id, accepted_json FROM rewrite_applications WHERE rewrite_id = ?", (rewrite_id,)
            ).fetchone()
        if not r:
            return None
        rw = dict(r)
        for key in ("tells", "changes", "pieces", "calls"):
            rw[key] = json.loads(rw.pop(f"{key}_json"))
        audit_json = rw.pop("audit_json")
        rw["audit"] = json.loads(audit_json) if audit_json else None
        rw["applied"] = (
            {"revision_id": app["revision_id"], "accepted": json.loads(app["accepted_json"])} if app else None
        )
        costs = [c["cost_usd"] for c in rw["calls"] if c["cost_usd"] is not None]
        rw["cost_usd"] = sum(costs) if costs else None
        return rw

    def latest_rewrite_for(self, revision_id: int) -> dict | None:
        with self._lock:
            r = self._db.execute(
                "SELECT id FROM rewrites WHERE revision_id = ? ORDER BY id DESC LIMIT 1", (revision_id,)
            ).fetchone()
        return self.get_rewrite(r["id"]) if r else None

    def rewrite_that_made(self, revision_id: int) -> int | None:
        """The proposal a 'rewrite' revision was applied from, if any."""
        with self._lock:
            r = self._db.execute(
                "SELECT rewrite_id FROM rewrite_applications WHERE revision_id = ?", (revision_id,)
            ).fetchone()
        return r["rewrite_id"] if r else None

    def apply_rewrite(self, rewrite_id: int, *, accepted: list[int], revision: dict) -> int:
        """Insert the new revision and the application in ONE transaction: a second
        application of the same proposal fails on the primary key and rolls both back."""
        with self._lock, self._db:
            rid = self._insert_revision(**revision)
            self._db.execute(
                "INSERT INTO rewrite_applications (rewrite_id, revision_id, accepted_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (rewrite_id, rid, json.dumps(sorted(accepted)), _now()),
            )
            return rid

    # --- cancelled runs ------------------------------------------------------------------

    def add_cancellation(self, *, session_id: int, kind: str, mode: str, instruction: str,
                         source_id: int | None, revision_id: int | None, killed_pids: list[int],
                         calls: list[CallStats], wall_ms: int) -> int:
        with self._lock, self._db:
            return self._db.execute(
                """INSERT INTO cancellations (session_id, kind, mode, instruction, source_id, revision_id,
                       killed_pids_json, calls_json, wall_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, kind, mode, instruction, source_id, revision_id, json.dumps(killed_pids),
                 _calls_json(calls), wall_ms, _now()),
            ).lastrowid

    def list_cancellations(self, session_id: int) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM cancellations WHERE session_id = ? ORDER BY id", (session_id,)
            ).fetchall()
        out = []
        for r in rows:
            c = dict(r)
            c["killed_pids"] = json.loads(c.pop("killed_pids_json"))
            c["calls"] = json.loads(c.pop("calls_json"))
            costs = [x["cost_usd"] for x in c["calls"] if x["cost_usd"] is not None]
            c["cost_usd"] = sum(costs) if costs else None
            out.append(c)
        return out

    # --- answers ----------------------------------------------------------------------

    def set_answer(self, question_id: int, value: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO answers (question_id, value, answered_at) VALUES (?, ?, ?)",
                (question_id, value, _now()),
            )

    def question_ids_of(self, revision_id: int) -> set[int]:
        with self._lock:
            rows = self._db.execute("SELECT id FROM questions WHERE revision_id = ?", (revision_id,)).fetchall()
        return {r["id"] for r in rows}

    def answered_questions(self, session_id: int) -> list[tuple[str, str]]:
        """(question text, answer) for the whole session, oldest first, latest answer per text."""
        with self._lock:
            rows = self._db.execute(
                """SELECT q.text, a.value FROM answers a
                   JOIN questions q ON q.id = a.question_id
                   JOIN revisions r ON r.id = q.revision_id
                   WHERE r.session_id = ? ORDER BY r.number, q.idx""",
                (session_id,),
            ).fetchall()
        latest: dict[str, str] = {}
        for r in rows:
            latest.pop(r["text"], None)
            latest[r["text"]] = r["value"]
        return list(latest.items())

    # --- settings ---------------------------------------------------------------------

    def get_settings(self) -> dict:
        with self._lock:
            rows = self._db.execute("SELECT key, value FROM settings").fetchall()
        return DEFAULT_SETTINGS | {r["key"]: r["value"] for r in rows if r["key"] in DEFAULT_SETTINGS}

    def update_settings(self, changes: dict) -> dict:
        for key, value in changes.items():
            if key not in DEFAULT_SETTINGS:
                raise ValueError(f"unknown setting {key!r}")
            value = str(value).strip()
            if key.endswith("_model") and not _MODEL.match(value):
                raise ValueError(f"{key}: not a model name: {value!r}")
            if key.endswith("_effort") and value not in EFFORTS:
                raise ValueError(f"{key}: effort must be one of {', '.join(EFFORTS)}")
        with self._lock, self._db:
            for key, value in changes.items():
                self._db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                                 (key, str(value).strip()))
        return self.get_settings()

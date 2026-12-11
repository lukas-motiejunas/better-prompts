"""Plain data passed between the web app, the store and the rewriting engine.

Nothing here talks to the CLI or the database. These are the shapes of the contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field

STAKES = ("low", "high")
AUDIT_KINDS = ("requirement", "quote", "attribution")
AUDIT_STATUSES = ("kept", "changed", "missing")


class EngineError(RuntimeError):
    """The engine could not produce a usable result (CLI failed, bad JSON, timeout)."""


@dataclass(frozen=True)
class Guidance:
    """The checkboxes and free text in the GUIDANCE column.

    `spelling_only` and `regroup` are mutually exclusive in the UI; if both arrive
    set, `regroup` wins (it is the more deliberate choice; see prompting.py).
    """

    spelling_only: bool = True
    regroup: bool = False
    adapt_claude_code: bool = False
    quotes_exact: bool = True
    keep_attribution: bool = True
    free_text: str = ""

    @classmethod
    def from_dict(cls, d: dict | None) -> Guidance:
        d = d or {}
        known = {f for f in cls.__dataclass_fields__}
        kw = {k: v for k, v in d.items() if k in known}
        for k in kw:
            if k != "free_text":
                kw[k] = bool(kw[k])
        kw["free_text"] = str(kw.get("free_text") or "")
        return cls(**kw)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass(frozen=True)
class Question:
    """An ambiguity the engine wants resolved. `default` is None unless it is one of `options`."""

    text: str
    options: list[str]
    default: str | None
    stakes: str = "low"  # "low" -> default pre-selected in the UI; "high" -> must be chosen
    why: str = ""


@dataclass(frozen=True)
class Answer:
    question: str
    answer: str


@dataclass(frozen=True)
class CallStats:
    """One CLI call. Cost/usage come from the CLI's JSON and are API-equivalent figures."""

    kind: str  # "rewrite" | "audit"
    model: str
    effort: str
    wall_ms: int  # measured by us, around the whole subprocess
    cli_duration_ms: int | None = None  # the CLI's own `duration_ms`
    cost_usd: float | None = None  # the CLI's `total_cost_usd`
    usage: dict = field(default_factory=dict)  # the CLI's `usage`
    # Where the structured result was read from: "structured_output" or the "result" text
    # fallback. Diagnostic only (not stored); it answers "did --json-schema take effect?".
    payload_field: str = ""


@dataclass(frozen=True)
class PassRequest:
    source: str
    guidance: Guidance
    model: str
    effort: str
    instruction: str = ""  # the chat bar message, if any
    previous_draft: str | None = None  # None on the first pass
    answers: tuple[Answer, ...] = ()


@dataclass(frozen=True)
class PassResult:
    draft: str
    questions: list[Question]
    changes: list[str]
    stats: CallStats


@dataclass(frozen=True)
class AuditRequest:
    source: str
    draft: str
    model: str
    effort: str


@dataclass(frozen=True)
class AuditItem:
    kind: str  # requirement | quote | attribution
    source_excerpt: str
    status: str  # kept | changed | missing
    note: str = ""
    draft_excerpt: str = ""


@dataclass(frozen=True)
class AuditResult:
    items: list[AuditItem]
    summary: str
    stats: CallStats


# --- the optional voice rewrite ---------------------------------------------------------


@dataclass(frozen=True)
class RewriteRequest:
    """Rewrite `draft` for clarity and voice, fixing the flagged `tells` (Tell.to_dict())."""

    draft: str
    tells: tuple[dict, ...]
    model: str
    effort: str
    instruction: str = ""  # the chat bar message, if any


@dataclass(frozen=True)
class RewriteResult:
    draft: str
    changes: list[str]
    stats: CallStats


@dataclass(frozen=True)
class MeaningAuditRequest:
    """Judge each hunk ({"id", "before", "after"}): does AFTER say what BEFORE says?"""

    hunks: tuple[dict, ...]
    model: str
    effort: str


@dataclass(frozen=True)
class MeaningVerdict:
    hunk: int
    same: bool
    reason: str = ""


@dataclass(frozen=True)
class MeaningAuditResult:
    verdicts: list[MeaningVerdict]
    summary: str
    stats: CallStats

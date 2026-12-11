"""The tell linter: flags AI-style writing tells in a draft. It never changes the text.

CONTRACT (tests/test_tells.py):
- Deterministic and local: regexes and word lists, no model, no randomness.
- Flag only. Each flag has a kind, a 1-based line and column in the ORIGINAL text, the
  excerpt it points at, and a one-line why. The rewriter may use the flags; the user
  decides what changes.
- Code (fenced blocks, `inline`) and quotes are masked first and never flagged: they are
  someone's exact words, and the rewriter must keep them verbatim.
- English only (ASSUMED; the study's open question 4). Lithuanian would need its own lists.

The word lists here are also the meaning gate's "added filler or hedge" vocabulary
(meaning.py imports them), so a phrase is defined in exactly one place.

These are heuristics, not grammar: "three short items" cannot tell a real three-item list
from rhythm padding. That is why they only flag.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .checks import _CODE, _QUOTE

# kind -> (label shown in the UI, one-line why)
KINDS: dict[str, tuple[str, str]] = {
    "dashes": ("Stacked dashes",
               "Two or more dashes in one sentence read as machine rhythm; use a comma, colon or a new sentence."),
    "not-but": ("Not X but Y",
                "'Not X but Y' sets up a contrast nobody claimed; say Y directly."),
    "triad": ("Group of three",
              "Three short items in a row often exist for rhythm; keep three only if all three are needed."),
    "filler": ("Filler",
               "Filler adds words, not meaning; delete it or say the point."),
    "hedge": ("Hedge",
              "A hedge softens the claim without saying how much; state the claim or its real limit."),
    "corporate": ("Corporate word",
                  "A corporate word hides the concrete action; say what actually happens."),
    "recap": ("Closing recap",
              "A closing recap repeats what the reader just read; end on the last real point."),
}

_APOS = r"['’]"  # straight or curly apostrophe

FILLER_PHRASES = (
    rf"it{_APOS}s worth noting", r"it is worth noting", rf"it{_APOS}s important to note",
    r"it is important to note", r"in real-world scenarios", r"at the end of the day",
    r"needless to say", r"it goes without saying", r"when it comes to",
    rf"in today{_APOS}s fast-paced world",
)
HEDGE_PHRASES = (
    r"broadly speaking", r"generally speaking", r"on the whole", r"in many respects",
    r"to some extent", r"for the most part", r"more or less", r"in a sense", r"arguably",
)
# Stems with their inflections. The excerpt is the word as written.
CORPORATE_WORDS = (
    r"leverag(?:e|es|ed|ing)", r"seamless(?:ly)?", r"robust(?:ly|ness)?",
    r"synerg(?:y|ies|istic)", r"comprehensive(?:ly)?",
    # ASSUMED: three clichés from the study's tell list (section 8.2) join this class.
    r"delv(?:e|es|ed|ing) into", r"tapestry", r"testament to",
)

FILLER_RE = re.compile(r"\b(?:" + "|".join(FILLER_PHRASES) + r")\b", re.I)
HEDGE_RE = re.compile(r"\b(?:" + "|".join(HEDGE_PHRASES) + r")\b", re.I)
CORPORATE_RE = re.compile(r"\b(?:" + "|".join(CORPORATE_WORDS) + r")\b", re.I)

_DASH = re.compile(r"—| -- | – ")
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*")
_NOT_BUT = re.compile(
    r"\bnot\s+(?:only\s+|just\s+|merely\s+)?[^.;:!?\n]{1,80}?,?\s+but\b"
    rf"|\b(?:it|this|that)(?:{_APOS}s|\s+is)\s+not\s+[^.;:!?\n]{{1,60}}?[,;—–]\s*(?:it|this|that)(?:{_APOS}s|\s+is)\b"
    rf"|\b\w+n{_APOS}t\s+(?:just\s+)?[^.;:!?\n]{{1,60}}?[,;—–]\s*(?:it|this|that|they)(?:{_APOS}s|{_APOS}re|\s+is|\s+are)\b",
    re.I,
)
_ITEM = r"[A-Za-z][\w'’-]*(?: [A-Za-z][\w'’-]*)?"  # one or two words, no digits
_TRIAD = re.compile(rf"\b{_ITEM}, {_ITEM},? (?:and|or) {_ITEM}\b")
_RECAP_LEAD = re.compile(
    r"^(?:in summary|in conclusion|to sum up|to summarize|to summarise|to recap|overall|"
    r"in short|all in all|ultimately|in essence)\b",
    re.I,
)
_RECAP_HEADING = re.compile(
    r"^#{1,6}\s+(?:summary|conclusion|conclusions|recap|in summary|key takeaways|takeaways)\s*#*\s*$", re.I
)
_INLINE_CODE = re.compile(r"`[^`\n]+`")


@dataclass(frozen=True)
class Tell:
    kind: str
    line: int  # 1-based
    col: int  # 1-based, in characters
    excerpt: str
    why: str

    def to_dict(self) -> dict:
        return {"kind": self.kind, "label": KINDS[self.kind][0], "line": self.line, "col": self.col,
                "excerpt": self.excerpt, "why": self.why}


def mask_protected(text: str) -> str:
    """The text with code and quotes blanked to spaces (newlines kept), same length, so
    every offset in the result is an offset in the original."""
    chars = list(text)
    spans = [m.span(1) for m in _CODE.finditer(text)]
    spans += [m.span() for m in _INLINE_CODE.finditer(text)]
    spans += [m.span() for m in _QUOTE.finditer(text)]
    for start, end in spans:
        for i in range(start, end):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)


def _position(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    col = offset - (text.rfind("\n", 0, offset) + 1) + 1
    return line, col


def _excerpt(s: str, limit: int = 90) -> str:
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _recap_offset(masked: str) -> int | None:
    """Offset of a recap that ends the text: a last paragraph led by a recap phrase, or a
    summary-style heading that is the last heading and has content before it."""
    paras = [(m.start(), m.group()) for m in re.finditer(r"\S(?:.|\n(?!\s*\n))*", masked)]
    if len(paras) < 2:
        return None
    last_start, last = paras[-1]
    if _RECAP_LEAD.match(last):
        return last_start
    # A "## Conclusion" heading followed only by its own paragraph(s) at the end.
    headings = [(m.start(), m.group()) for m in re.finditer(r"(?m)^#{1,6}\s+.*$", masked)]
    if headings:
        h_start, h_text = headings[-1]
        if _RECAP_HEADING.match(h_text.strip()) and masked[:h_start].strip():
            return h_start
    return None


def lint(text: str) -> list[Tell]:
    masked = mask_protected(text)
    found: list[tuple[int, str, str]] = []  # (offset, kind, excerpt)

    for m in _SENTENCE.finditer(masked):
        dashes = list(_DASH.finditer(m.group()))
        if len(dashes) >= 2:
            first = m.start() + dashes[0].start() + (1 if dashes[0].group().startswith(" ") else 0)
            found.append((first, "dashes", _excerpt(text[m.start():m.end()])))
        triad = _TRIAD.search(m.group())
        if triad:
            found.append((m.start() + triad.start(), "triad", text[m.start() + triad.start():m.start() + triad.end()]))

    for m in _NOT_BUT.finditer(masked):
        found.append((m.start(), "not-but", _excerpt(text[m.start():m.end()])))
    for regex, kind in ((FILLER_RE, "filler"), (HEDGE_RE, "hedge"), (CORPORATE_RE, "corporate")):
        for m in regex.finditer(masked):
            found.append((m.start(), kind, text[m.start():m.end()]))

    recap = _recap_offset(masked)
    if recap is not None:
        found.append((recap, "recap", _excerpt(text[recap:].split("\n\n")[0])))

    out = []
    for offset, kind, excerpt in sorted(found, key=lambda f: f[0]):
        line, col = _position(text, offset)
        out.append(Tell(kind=kind, line=line, col=col, excerpt=excerpt, why=KINDS[kind][1]))
    return out

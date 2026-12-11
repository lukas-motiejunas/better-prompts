"""Split an old draft and a rewritten draft into hunks the user accepts or rejects one by one.

AXIOMS (tests/test_hunks.py):
- The unit is a whole sentence (or a whole fenced code block, or a blank line). A hunk is a
  run of changed units, so any mix of accepted and rejected hunks yields whole sentences.
- `segments(t)` rejoins to `t` exactly, and `align(a, b)` is lossless: accepting no hunk
  gives `a` byte for byte, accepting all gives `b`.
- When a changed run has as many sentences before as after, the sentences are paired one
  to one (one hunk each), so a rewrite of three sentences can be judged sentence by
  sentence. ASSUMED: equal counts mean the model rewrote sentence by sentence. With
  unequal counts (a split or a merge) the whole run is one hunk.
- Pieces are stored as-is with the proposal, so applying later does not depend on this
  module's splitting rules staying the same.

A sentence ends at . ! or ? (plus closing quotes or brackets) followed by spaces, or at a
line end. "e.g. this" splits after "e.g."; that only makes hunks smaller, never loses text.
"""

from __future__ import annotations

import difflib
import re

_FENCE = re.compile(r"^\s*```")
_SENT_END = re.compile(r"[.!?]+[\"')\]’”]*[ \t]+")


def _sentences(line: str) -> list[str]:
    """A line (with its newline, if any) split after each sentence end."""
    out, start = [], 0
    for m in _SENT_END.finditer(line):
        if m.end() < len(line.rstrip("\n")):  # a sentence end in the middle of the line
            out.append(line[start : m.end()])
            start = m.end()
    out.append(line[start:])
    return [s for s in out if s]


def segments(text: str) -> list[str]:
    out: list[str] = []
    block: list[str] | None = None
    for line in text.splitlines(keepends=True):
        if block is not None:
            block.append(line)
            if _FENCE.match(line):
                out.append("".join(block))
                block = None
        elif _FENCE.match(line):
            block = [line]
        else:
            out.extend(_sentences(line))
    if block is not None:  # an unclosed fence: keep it whole
        out.append("".join(block))
    return out


def align(before: str, after: str) -> list[dict]:
    """Pieces: {"equal": text} or {"id": n, "before": text, "after": text}, ids from 1."""
    a, b = segments(before), segments(after)
    pieces: list[dict] = []
    next_id = 1

    def hunk(old: list[str], new: list[str]) -> None:
        nonlocal next_id
        pieces.append({"id": next_id, "before": "".join(old), "after": "".join(new)})
        next_id += 1

    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            pieces.append({"equal": "".join(a[i1:i2])})
        elif op == "replace" and i2 - i1 == j2 - j1:
            for old, new in zip(a[i1:i2], b[j1:j2]):
                hunk([old], [new])
        else:
            hunk(a[i1:i2], b[j1:j2])
    return pieces


def hunks_of(pieces: list[dict]) -> list[dict]:
    return [p for p in pieces if "id" in p]


def apply_hunks(pieces: list[dict], accepted: set[int]) -> str:
    """The old text with exactly the accepted hunks swapped in."""
    out = []
    for p in pieces:
        if "equal" in p:
            out.append(p["equal"])
        else:
            out.append(p["after"] if p["id"] in accepted else p["before"])
    return "".join(out)

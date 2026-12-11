"""Split an old draft and a rewritten draft into hunks the user accepts or rejects one by one.

AXIOMS (tests/test_hunks.py):
- The unit is a whole sentence (or a whole fenced code block, or a blank line). A hunk is a
  run of changed units, so any mix of accepted and rejected hunks yields whole sentences.
- `segments(t)` rejoins to `t` exactly, and `align(a, b)` is lossless: accepting no hunk
  gives `a` byte for byte, accepting all gives `b`.
- Inside a changed run, old and new sentences are ALIGNED: each old sentence is matched to
  the new sentence(s) it became, allowing splits (1 -> 2 or 3), merges (2 or 3 -> 1),
  plain rewrites (1 -> 1), and pure insertions or deletions. The alignment maximises the
  number of words the groups share (a small dynamic programme), and each changed group is
  one hunk. So a rewrite that splits two of five sentences still gives five hunks.
  (Recorded: before this, the second real run produced one all-or-nothing hunk.)
- Above _ALIGN_LIMIT sentence pairs in one run, the alignment would be slow, so the run
  falls back to one-to-one pairing when the counts match, else one hunk.
- Pieces are stored as-is with the proposal, so applying later does not depend on this
  module's splitting rules staying the same.

A sentence ends at . ! or ? (plus closing quotes or brackets) followed by spaces, or at a
line end. "e.g. this" splits after "e.g."; that only makes hunks smaller, never loses text.
"""

from __future__ import annotations

import difflib
import re

_FENCE = re.compile(r"^\s*```")
_WORDS = re.compile(r"\w+")
_ALIGN_LIMIT = 2_500  # old sentences x new sentences in one changed run
# (old count, new count) of one aligned group. 1-1 first, so ties prefer it.
_MOVES = ((1, 1), (1, 2), (2, 1), (1, 3), (3, 1), (1, 0), (0, 1))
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


def _shared_words(a: list[str], b: list[str]) -> int:
    if not a or not b:
        return 0
    return sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())


def _align_run(old: list[str], new: list[str]) -> list[tuple[list[str], list[str]]]:
    """Group a changed run of sentences into (old group, new group) pairs, in order."""
    n, m = len(old), len(new)
    if n * m > _ALIGN_LIMIT:
        return list(zip(([o] for o in old), ([w] for w in new))) if n == m else [(old, new)]
    ow = [_WORDS.findall(x.lower()) for x in old]
    nw = [_WORDS.findall(x.lower()) for x in new]
    NEG = float("-inf")
    best = [[NEG] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    best[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            if best[i][j] == NEG:
                continue
            for di, dj in _MOVES:
                ii, jj = i + di, j + dj
                if ii > n or jj > m:
                    continue
                a = [w for k in range(i, ii) for w in ow[k]]
                b = [w for k in range(j, jj) for w in nw[k]]
                # Shared words, minus a tiny cost for anything but 1-1, so ties pair up.
                score = best[i][j] + _shared_words(a, b) - (0 if (di, dj) == (1, 1) else 0.001)
                if score > best[ii][jj]:
                    best[ii][jj], back[ii][jj] = score, (di, dj)
    groups = []
    i, j = n, m
    while i or j:
        di, dj = back[i][j]
        groups.append((old[i - di : i], new[j - dj : j]))
        i, j = i - di, j - dj
    return groups[::-1]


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
        elif op == "replace":
            for old, new in _align_run(a[i1:i2], b[j1:j2]):
                if "".join(old) == "".join(new):
                    pieces.append({"equal": "".join(old)})
                else:
                    hunk(old, new)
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

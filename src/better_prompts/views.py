"""Server-side rendering of a revision: the Markdown preview and the diff against the source.

SAFETY: the draft is model output derived from untrusted text. The preview renders it with
raw HTML disabled (markdown-it escapes it, and its link validator drops javascript: URLs),
so a draft can never run script in the page. The app shows drafts; it never executes them.
"""

from __future__ import annotations

import difflib
import html as _html
import re

from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def render_markdown(text: str) -> str:
    return _md.render(text)


# A token is a word with the whitespace that follows it. We MATCH on the stripped word but
# RENDER the original token, so a moved line break is not a change and nothing is lost.
# (Matching bare whitespace tokens made difflib crawl: measured >2 min on 60k characters.)
_TOKEN = re.compile(r"\s+|\S+\s*")
# Above this many words, fall back to a line-level diff to keep the page responsive
# (word-level measured ~2.2 s at 10k words on an adversarial text; it grows quadratically).
WORD_DIFF_LIMIT = 30_000


def _tokens(text: str) -> tuple[list[str], list[str]]:
    toks = _TOKEN.findall(text)
    return toks, [t.strip() for t in toks]


def _line_tokens(text: str) -> tuple[list[str], list[str]]:
    toks = text.splitlines(keepends=True)
    return toks, [" ".join(t.split()) for t in toks]


def _words(tokens: list[str]) -> int:
    return sum(len(t.split()) for t in tokens)


def diff_html(source: str, result: str) -> tuple[str, dict]:
    """Inline diff of source -> result as escaped HTML with <del>/<ins>, plus word counts."""
    a, ka = _tokens(source)
    b, kb = _tokens(result)
    if max(len(ka), len(kb)) > WORD_DIFF_LIMIT:
        a, ka = _line_tokens(source)
        b, kb = _line_tokens(result)
    esc = _html.escape
    out: list[str] = []
    deleted = inserted = 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
        if op == "equal":
            out.append(esc("".join(b[j1:j2])))
            continue
        if op in ("delete", "replace"):
            out.append(f"<del>{esc(''.join(a[i1:i2]))}</del>")
            deleted += _words(a[i1:i2])
        if op in ("insert", "replace"):
            out.append(f"<ins>{esc(''.join(b[j1:j2]))}</ins>")
            inserted += _words(b[j1:j2])
    return "".join(out), {"deleted_words": deleted, "inserted_words": inserted}

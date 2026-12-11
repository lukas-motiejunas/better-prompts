"""Model-free faithfulness checks that run on every revision, Fast mode included.

They catch only the mechanical omissions: a quote or a fenced code block from the source
that no longer appears verbatim in the draft. Meaning changes and attribution need the
Deep audit. A finding here is a prompt to look, not proof of a bug: a quote may have been
merged on purpose. The "changes" list should say so.
"""

from __future__ import annotations

import re

# An opening quote must not follow a word character (so 5" is inches, not a quote), and
# the quoted text must be 2+ characters on one line and must not start or end with a space.
_QUOTE = re.compile(
    r'(?<!\w)"(?!\s)[^"\n]{2,}?(?<!\s)"'  # "straight"
    r"|(?<!\w)“[^”\n]{2,}?”"  # “curly”
    r"|„[^“”\n]{2,}?[“”]"  # „Lithuanian/German“
)
_CODE = re.compile(r"^```[^\n]*\n(.*?)\n```", re.S | re.M)


def extract_quotes(text: str) -> list[str]:
    """Quoted spans, quote marks included, first occurrence order, each once."""
    seen: dict[str, None] = {}
    for m in _QUOTE.finditer(text):
        seen.setdefault(m.group(0), None)
    return list(seen)


def extract_code_blocks(text: str) -> list[str]:
    return [m.group(1) for m in _CODE.finditer(text)]


def local_findings(source: str, draft: str) -> list[dict]:
    """Quotes and code blocks of the source whose text is not in the draft verbatim."""
    findings = []
    for q in extract_quotes(source):
        inner = q[1:-1]
        if inner not in draft:
            findings.append({"kind": "quote", "excerpt": q})
    for block in extract_code_blocks(source):
        if block.strip() not in draft:
            findings.append({"kind": "code", "excerpt": block.strip()})
    return findings

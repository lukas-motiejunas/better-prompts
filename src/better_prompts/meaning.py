"""The meaning gate: deterministic checks that BLOCK a rewritten hunk which changes meaning.

CONTRACT (tests/test_meaning.py; each check is pinned by a failure the rewriter study
recorded, see proposals/rewriter-study/study.md sections 2.2, 3, 4 and 5):
- `meaning_check(before, after)` returns a list of reasons, `{"check", "why"}`. An empty
  list means the hunk may be offered; any reason means it is blocked and cannot be
  accepted (service.py refuses it even if a client sends it).
- It errs toward blocking. A false block costs one lost improvement; a false pass lets a
  meaning change into the draft, which is what this exists to prevent.
- It compares word classes and counts, not grammar. It cannot see a reference change
  ("this" now pointing elsewhere) or a word-sense drift ("problem" becoming "obstacle");
  the optional Deep audit (a second Claude call) is there for those.
- English only (ASSUMED), like the tell linter.

The checks, in the order they are reported:
  numbers      digits, percentages, amounts and number words: same multiset
  dates        years, month and day names, "next month", "last quarter": same multiset
  protected    quotes, code, citations, URLs, placeholders: same multiset, verbatim
  negation     not / no / never / none / without ... ("didn't" = "did not"): same count
  certainty    must / may / should / always / will / suggests / confirms ...: same multiset
  connectives  cause (because, so ...), contrast (but, although, while ...) and condition
               (if, unless, until) words: same count per class
  who          the same people and pronouns, the same subject leading each sentence, and
               no new passive voice (a passive hides who acts)
  added-filler no new filler, hedge or corporate word from the tell linter's lists
"""

from __future__ import annotations

import re
from collections import Counter

from .checks import _CODE, _QUOTE
from .hunks import segments
from .tells import CORPORATE_RE, FILLER_RE, HEDGE_RE

CHECKS = ("numbers", "dates", "protected", "negation", "certainty", "connectives", "who", "added-filler")

# --- normalisation ------------------------------------------------------------------------

_CONTRACTIONS = [
    (re.compile(r"\bwon't\b"), "will not"),
    (re.compile(r"\bshan't\b"), "shall not"),
    (re.compile(r"\bcan't\b"), "can not"),
    (re.compile(r"\bcannot\b"), "can not"),
    (re.compile(r"n't\b"), " not"),
    (re.compile(r"'ll\b"), " will"),
    (re.compile(r"'d\b"), " would"),
]


def _norm(text: str) -> str:
    """Lowercase, straight apostrophes, contractions expanded."""
    t = text.replace("’", "'").replace("‘", "'").lower()
    for rx, repl in _CONTRACTIONS:
        t = rx.sub(repl, t)
    return t


def _count_phrases(text: str, phrases: tuple[str, ...]) -> Counter:
    """How often each phrase occurs as whole words in normalised text."""
    out: Counter = Counter()
    for p in phrases:
        n = len(re.findall(r"(?<![\w'])" + re.escape(p) + r"(?![\w'])", text))
        if n:
            out[p] = n
    return out


def _diff(before: Counter, after: Counter) -> str:
    gone = list((before - after).elements())
    new = list((after - before).elements())
    parts = []
    if gone:
        parts.append("removed " + ", ".join(f"'{x}'" for x in gone))
    if new:
        parts.append("added " + ", ".join(f"'{x}'" for x in new))
    return "; ".join(parts)


# --- protected spans ------------------------------------------------------------------------

_INLINE_CODE = re.compile(r"`[^`\n]+`")
_CITATION = re.compile(
    r"\([^()\n]*\b(?:1[89]|20)\d{2}[a-z]?\)"  # (Smith & Lee, 2022)
    r"|\[\d+(?:\s*[,–-]\s*\d+)*\]"  # [3], [1, 4], [2-5]
    r"|\\cite[pt]?\{[^}\n]*\}"  # \cite{key}
)
_URL = re.compile(r"https?://[^\s)>\]]+")
_PLACEHOLDER = re.compile(
    r"\{\{[^{}\n]+\}\}|\{[A-Za-z_][\w.-]*\}|<[A-Z][A-Z0-9_]+>|\$[A-Z][A-Z0-9_]+\b"
    r"|\[(?:TODO|TBD|unclear:[^\]\n]*|[A-Z][A-Z0-9_ ]{2,})\]"
)


def _protected(text: str) -> Counter:
    spans = [m.group(0) for m in _CODE.finditer(text)]
    rest = _CODE.sub(" ", text)
    for rx in (_INLINE_CODE, _QUOTE, _CITATION, _URL, _PLACEHOLDER):
        spans += rx.findall(rest)
    return Counter(spans)


# --- numbers and dates ------------------------------------------------------------------------

_YEAR = r"(?:1[89]|20)\d{2}"
_NUMBER = re.compile(r"[$€£]?\d+(?:[.,]\d+)*(?:\s?%|\s?percent\b)?|\b(?:[a-z]+)\b")
_NUMBER_WORDS = {
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty",
    "ninety", "hundred", "thousand", "million", "billion", "dozen", "half", "twice", "double",
    "triple", "thrice",
}
_MONTHS = ("january", "february", "march", "april", "june", "july", "august", "september",
           "october", "november", "december")
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DATE = re.compile(
    rf"\b{_YEAR}\b"
    rf"|\b(?:{'|'.join(_MONTHS + _DAYS)})\b"
    r"|\bmay\s+\d{1,2}\b|\b\d{1,2}(?:st|nd|rd|th)?\s+may\b"  # "May" only next to a day number
    r"|\b(?:today|tomorrow|yesterday|tonight)\b"
    r"|\b(?:next|last|this|previous|coming|past)\s+(?:week|month|quarter|year|weekend|sprint|"
    + "|".join(_DAYS) + r")\b"
    r"|\bq[1-4]\b"
)


def _numbers(text: str) -> Counter:
    t = _DATE.sub(" ", _norm(text))  # years and day numbers are dates, checked separately
    out: Counter = Counter()
    for m in _NUMBER.finditer(t):
        tok = m.group(0)
        if tok[0].isalpha():
            if tok in _NUMBER_WORDS:
                out[tok] += 1
            continue
        tok = re.sub(r"(?<=\d),(?=\d{3}\b)", "", tok)  # 1,204 == 1204
        tok = re.sub(r"\s?percent$", "%", tok).replace(" %", "%")
        out[tok] += 1
    return out


def _dates(text: str) -> Counter:
    return Counter(" ".join(m.group(0).split()) for m in _DATE.finditer(_norm(text)))


# --- negation, certainty, connectives -------------------------------------------------------

_NEGATIONS = ("not", "no", "never", "none", "nobody", "nothing", "nowhere", "neither", "nor", "without")

# Lemma -> the word forms that count as it. Any change in this multiset is a change in how
# sure or how binding a claim is ("should" -> "will"; "suggests" -> "confirms").
_CERTAINTY_FORMS = {
    "must": ("must",), "may": ("may",), "might": ("might",), "should": ("should",),
    "shall": ("shall",), "will": ("will",), "would": ("would",), "can": ("can",), "could": ("could",),
    "always": ("always",), "usually": ("usually",), "often": ("often",), "sometimes": ("sometimes",),
    "rarely": ("rarely",), "likely": ("likely",), "unlikely": ("unlikely",), "probably": ("probably",),
    "possibly": ("possibly",), "perhaps": ("perhaps",), "maybe": ("maybe",), "certainly": ("certainly",),
    "definitely": ("definitely",), "clearly": ("clearly",), "obviously": ("obviously",),
    "evidently": ("evidently",), "ostensibly": ("ostensibly",), "apparently": ("apparently",),
    "undoubtedly": ("undoubtedly",), "indisputably": ("indisputably",), "categorically": ("categorically",),
    "conclusively": ("conclusively",), "required": ("required", "requires", "require"),
    "suggest": ("suggest", "suggests", "suggested", "suggesting"),
    "show": ("show", "shows", "showed", "shown", "showing"),
    "prove": ("prove", "proves", "proved", "proven", "proving"),
    "confirm": ("confirm", "confirms", "confirmed", "confirming"),
    "indicate": ("indicate", "indicates", "indicated", "indicating"),
    "demonstrate": ("demonstrate", "demonstrates", "demonstrated", "demonstrating"),
}
_FORM_TO_LEMMA = {form: lemma for lemma, forms in _CERTAINTY_FORMS.items() for form in forms}

# Words of one class may replace each other ("however" -> "yet"); the count per class must hold.
# ASSUMED: "while" counts as contrast (it is that or time, and both carry meaning); "since"
# counts as cause; "until" counts as condition.
CONNECTIVES = {
    "cause": ("because", "since", "so", "therefore", "thus", "hence", "consequently",
              "as a result", "in turn", "due to", "which means", "so that"),
    "contrast": ("but", "however", "although", "though", "yet", "whereas", "while",
                 "nevertheless", "nonetheless", "even so", "then again", "in contrast",
                 "on the other hand", "instead", "despite", "in spite of"),
    "condition": ("if", "unless", "until", "provided that"),
}
_NOT_CONNECTIVE = re.compile(r"\b(?:so (?:far|much|many|long)|or so|and so on|even if|as if)\b")
# In "not X but Y" the "but" corrects X; it links no two claims. Rewriting it as "Y, not X"
# (the fix for that tell) keeps the "not", which the negation check still counts.
# A "but" after a comma, or followed by a new subject ("but it was slow"), opens a clause:
# that is a real contrast and still counts.
# X itself has no comma; one comma right before "but" is allowed ("not as a nice-to-have,
# but as a hard limit", recorded by the first real run).
_CORRECTIVE_BUT = re.compile(
    r"(\bnot\s+(?:only\s+|just\s+|merely\s+)?[^.;:!?,\n]{1,60}?,?\s+)but\b"
    r"(?!\s+(?:it|we|they|he|she|i|you|this|that|there|these|those)\b)"
)


def _connectives(text: str) -> dict[str, Counter]:
    t = _NOT_CONNECTIVE.sub(" ", _norm(text))
    t = _CORRECTIVE_BUT.sub(r"\1", t)
    out = {}
    for cls, words in CONNECTIVES.items():
        counts = _count_phrases(t, words)
        # Longer phrases contain shorter ones ("so that" has "so"; "even so" has "so"):
        # count each occurrence once, under the longer phrase.
        for long in [w for w in words if " " in w]:
            for short in words:
                if short != long and re.search(rf"\b{re.escape(short)}\b", long):
                    counts[short] -= counts[long]
        out[cls] = +counts
    return out


# --- who does what ------------------------------------------------------------------------------

_PRONOUN_FAMILY = {}
for _family, _forms in {
    "we": ("we", "us", "our", "ours", "ourselves"), "I": ("i", "me", "my", "mine", "myself"),
    "you": ("you", "your", "yours", "yourself", "yourselves"),
    "they": ("they", "them", "their", "theirs", "themselves"),
    "he": ("he", "him", "his", "himself"), "she": ("she", "her", "hers", "herself"),
}.items():
    for _f in _forms:
        _PRONOUN_FAMILY[_f] = _family

_WORD = re.compile(r"[^\W\d_][^\W_]*(?:['’][^\W\d_]+)?")
_PASSIVE = re.compile(
    r"\b(?:is|are|was|were|be|been|being|get|gets|got|gotten)\s+(?:\w+ly\s+)?\w+(?:ed|en)\b", re.I
)
_LEAD = re.compile(r"^[\s>#*+\-\d.)\[\]\"“„'‘(]*")  # Markdown markers and opening punctuation


def _name_vocabulary(*texts: str) -> set[str]:
    """Capitalized words seen mid-sentence somewhere: these are names. A word seen only at a
    sentence start ("Most", "Delays") is not trusted to be one."""
    names: set[str] = set()
    lower: set[str] = set()
    for text in texts:
        for seg in segments(text):
            for line in seg.split("\n"):
                body = _LEAD.sub("", line)
                for m in _WORD.finditer(body):
                    w = m.group(0)
                    before_word = body[: m.start()].rstrip()
                    # Mid-sentence: some text precedes it, and not a colon or an opening quote.
                    mid = before_word != "" and before_word[-1] not in ":“\"„("
                    if w[0].islower():
                        lower.add(w.lower())
                    elif mid and any(c.islower() for c in w):
                        names.add(w)
    skip = set(_MONTHS) | set(_DAYS) | {"may"}
    return {n for n in names if n.lower() not in lower and n.lower() not in skip}


def _agents(text: str, names: set[str]) -> tuple[set[str], list[str]]:
    """(every agent mentioned, the first agent of each sentence with repeats collapsed)."""
    mentioned: set[str] = set()
    leads: list[str] = []
    for seg in segments(text):
        first = None
        for m in _WORD.finditer(seg):
            w = m.group(0)
            agent = _PRONOUN_FAMILY.get(w.replace("’", "'").lower()) or (w if w in names else None)
            if agent:
                mentioned.add(agent)
                first = first or agent
        if first and (not leads or leads[-1] != first):
            leads.append(first)
    return mentioned, leads


# --- the gate -----------------------------------------------------------------------------------


def meaning_check(before: str, after: str, *, context: str = "") -> list[dict]:
    """Reasons to block the change from `before` to `after` (empty: the hunk may be offered).

    `context` is any further text (the whole old and new drafts) used only to learn which
    capitalized words are names."""
    reasons: list[dict] = []

    def block(check: str, why: str) -> None:
        reasons.append({"check": check, "why": why})

    if d := _diff(_numbers(before), _numbers(after)):
        block("numbers", f"Numbers or amounts changed: {d}.")
    if d := _diff(_dates(before), _dates(after)):
        block("dates", f"Dates changed: {d}.")
    if d := _diff(_protected(before), _protected(after)):
        block("protected", f"A quote, code, citation, link or placeholder is not verbatim: {d}.")

    nb, na = _norm(before), _norm(after)
    neg_b, neg_a = _count_phrases(nb, _NEGATIONS), _count_phrases(na, _NEGATIONS)
    if sum(neg_b.values()) != sum(neg_a.values()):
        block("negation", f"Negation changed: {_diff(neg_b, neg_a)}.")

    def certainty(t: str) -> Counter:
        return Counter(_FORM_TO_LEMMA[w] for w in re.findall(r"[a-z]+", t) if w in _FORM_TO_LEMMA)

    if d := _diff(certainty(nb), certainty(na)):
        block("certainty", f"How sure or how binding a claim is changed: {d}.")

    cb, ca = _connectives(before), _connectives(after)
    for cls in CONNECTIVES:
        if sum(cb[cls].values()) != sum(ca[cls].values()):
            block("connectives", f"A {cls} link changed: {_diff(cb[cls], ca[cls])}.")

    names = _name_vocabulary(before, after, context)
    (who_b, leads_b), (who_a, leads_a) = _agents(before, names), _agents(after, names)
    if who_b != who_a:
        block("who", f"Who is involved changed: {_diff(Counter(who_b), Counter(who_a))}.")
    elif leads_b != leads_a:
        block("who", f"Who does what changed: sentences led by {leads_b} now led by {leads_a}.")
    if len(_PASSIVE.findall(after)) > len(_PASSIVE.findall(before)):
        block("who", "A new passive voice hides who acts; keep the person or group doing it.")

    added = []
    for rx in (FILLER_RE, HEDGE_RE, CORPORATE_RE):
        b = Counter(m.lower() for m in rx.findall(before.replace("’", "'")))
        a = Counter(m.lower() for m in rx.findall(after.replace("’", "'")))
        added += list((a - b).elements())
    if added:
        block("added-filler", "Adds filler, a hedge or a corporate word: " + ", ".join(f"'{x}'" for x in added) + ".")
    return reasons

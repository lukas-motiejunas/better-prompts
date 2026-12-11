"""The tell linter: deterministic, local, flag-only.

Each test plants one kind of tell and checks the flag carries a location (line, column)
and a one-line why. Text inside code and quotes is never flagged: it is someone's exact
words, and the rewriter must not touch it.
"""

from better_prompts.tells import KINDS, lint


def kinds(text):
    return [t.kind for t in lint(text)]


def test_every_kind_has_a_why_and_a_label():
    assert set(KINDS) == {"dashes", "not-but", "triad", "filler", "hedge", "corporate", "recap"}
    for kind, (label, why) in KINDS.items():
        assert label and why and "\n" not in why, kind


def test_stacked_em_dashes_in_one_sentence_are_flagged_with_line_and_column():
    text = "# Plan\n\nThe fix is small — one line — and safe.\nA single dash — is fine."
    tells = lint(text)
    assert [t.kind for t in tells] == ["dashes"]
    t = tells[0]
    assert (t.line, t.col) == (3, 18)  # the first dash of the stack
    assert "one line" in t.excerpt
    assert t.why


def test_a_spaced_double_hyphen_counts_as_a_dash():
    assert kinds("We ship -- today -- if it builds.") == ["dashes"]


def test_not_x_but_y_is_flagged():
    assert kinds("This is not a bug but a missing feature.") == ["not-but"]
    assert kinds("It's not a rewrite, it's a cleanup.") == ["not-but"]
    assert kinds("It does not crash.") == []


def test_a_group_of_three_short_items_is_flagged_once():
    assert kinds("The new flow is faster, simpler and safer.") == ["triad"]
    assert kinds("Bring tea, milk, and sugar.") == ["triad"]
    assert kinds("Pick red, green or blue.") == ["triad"]
    assert kinds("Steps 1, 2 and 3 are done.") == []  # numbers are a count, not rhythm
    assert kinds("Bring tea and milk.") == []


def test_filler_and_hedges_are_flagged_including_curly_apostrophes():
    text = ("Broadly speaking, it works. On the whole, it is fine.\n"
            "It’s worth noting that it runs in real-world scenarios.")
    assert kinds(text) == ["hedge", "hedge", "filler", "filler"]


def test_corporate_words_are_flagged_in_any_inflection():
    text = "We leveraged a robust, seamless and comprehensive synergy."
    found = [t for t in lint(text) if t.kind == "corporate"]
    assert [t.excerpt.lower() for t in found] == ["leveraged", "robust", "seamless", "comprehensive", "synergy"]


def test_a_closing_recap_is_flagged_only_at_the_end():
    body = "First point.\n\nSecond point.\n\n"
    assert kinds(body + "In summary, both points hold.") == ["recap"]
    assert kinds("In summary, here is the plan.\n\n" + body) == []
    assert kinds(body + "## Conclusion\n\nBoth points hold.") == ["recap"]
    assert kinds("Overall, the plan works.") == []  # one paragraph: nothing to recap


def test_code_and_quotes_are_never_flagged():
    text = (
        'Rūta wrote "a robust — seamless — fix" and left.\n\n'
        "Run `leverage --all` first.\n\n"
        "```\nrobust = not_this but_that\n```\n"
    )
    assert lint(text) == []


def test_locations_point_at_the_original_text():
    text = "Line one.\nWe leverage it."
    (t,) = lint(text)
    assert (t.line, t.col, t.excerpt) == (2, 4, "leverage")
    assert text.splitlines()[t.line - 1][t.col - 1:].startswith(t.excerpt)


def test_the_planted_sample_finds_every_kind():
    sample = (
        "Our team leveraged a robust pipeline — fast — and cheap.\n"
        "This is not a rewrite but a cleanup.\n"
        "It is quick, clear and safe. Broadly speaking, it's worth noting the gains.\n\n"
        "In conclusion, the cleanup works."
    )
    assert set(kinds(sample)) == set(KINDS)

"""Hunks: the unit a user accepts or rejects in a voice rewrite.

A hunk is a run of whole sentences (or a whole code block), so any mix of accepted and
rejected hunks still yields whole sentences. Nothing is lost: with no hunk accepted the
result is the old draft byte for byte, with all accepted it is the new one.
"""

import random

from better_prompts.hunks import align, apply_hunks, hunks_of, segments

DRAFT = (
    "# Plan\n"
    "\n"
    "We ship on Friday. It is safe. Tests pass.\n"
    "\n"
    "```\n"
    "run --fast. then stop.\n"
    "```\n"
    "Ask Rūta first!\n"
)


def test_segments_rejoin_to_the_exact_text():
    assert "".join(segments(DRAFT)) == DRAFT


def test_segments_are_sentences_and_a_code_block_stays_whole():
    segs = segments(DRAFT)
    assert "We ship on Friday. " in segs and "It is safe. " in segs and "Tests pass.\n" in segs
    assert "```\nrun --fast. then stop.\n```\n" in segs


def test_identical_texts_have_no_hunks():
    assert hunks_of(align(DRAFT, DRAFT)) == []


def test_one_changed_sentence_is_one_hunk_of_that_sentence():
    new = DRAFT.replace("It is safe. ", "It is low-risk. ")
    (h,) = hunks_of(align(DRAFT, new))
    assert (h["id"], h["before"], h["after"]) == (1, "It is safe. ", "It is low-risk. ")


def test_same_count_rewrites_pair_up_one_hunk_per_sentence():
    new = DRAFT.replace("We ship on Friday. It is safe. Tests pass.", "We ship Friday. It's safe. All tests pass.")
    hs = hunks_of(align(DRAFT, new))
    assert [(h["before"], h["after"]) for h in hs] == [
        ("We ship on Friday. ", "We ship Friday. "),
        ("It is safe. ", "It's safe. "),
        ("Tests pass.\n", "All tests pass.\n"),
    ]


def test_a_merge_of_two_sentences_is_one_hunk():
    new = DRAFT.replace("It is safe. Tests pass.", "It is safe because tests pass.")
    (h,) = hunks_of(align(DRAFT, new))
    assert h["before"] == "It is safe. Tests pass.\n" and h["after"] == "It is safe because tests pass.\n"


def test_pure_insertions_and_deletions_are_hunks_too():
    added = DRAFT.replace("Tests pass.\n", "Tests pass. CI is green.\n")
    (h,) = hunks_of(align(DRAFT, added))
    assert h["before"] in ("Tests pass.\n", "") and "CI is green." in h["after"]
    removed = DRAFT.replace("It is safe. ", "")
    (h,) = hunks_of(align(DRAFT, removed))
    assert (h["before"], h["after"]) == ("It is safe. ", "")


def test_apply_takes_only_accepted_hunks():
    new = DRAFT.replace("We ship on Friday. It is safe. Tests pass.", "We ship Friday. It's safe. All tests pass.")
    pieces = align(DRAFT, new)
    assert apply_hunks(pieces, set()) == DRAFT
    assert apply_hunks(pieces, {1, 2, 3}) == new
    assert apply_hunks(pieces, {2}) == DRAFT.replace("It is safe.", "It's safe.")


def test_any_subset_of_hunks_rejoins_cleanly_on_random_edits():
    rng = random.Random(7)
    words = "alpha beta gamma delta. epsilon zeta! eta theta? iota\n\nkappa lambda. mu".split(" ")
    for _ in range(200):
        a = " ".join(rng.choice(words) for _ in range(rng.randint(0, 30)))
        b = " ".join(rng.choice(words) for _ in range(rng.randint(0, 30)))
        pieces = align(a, b)
        ids = [h["id"] for h in hunks_of(pieces)]
        assert apply_hunks(pieces, set()) == a
        assert apply_hunks(pieces, set(ids)) == b
        assert ids == list(range(1, len(ids) + 1))

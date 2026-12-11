"""The meaning gate: a rewritten hunk is BLOCKED if it changes what the text claims.

Every check is pinned by a failure the rewriter study recorded
(proposals/rewriter-study/study.md). The "before" texts are the study's own sample
paragraphs (written by the study's author, section 4). The "after" texts are written here
to reproduce each recorded failure class; none is copied from the humanizer's output.
Each blocked test also has a passing twin, so a check cannot pass by blocking everything.
"""

import pytest

from better_prompts.meaning import CHECKS, meaning_check

# Study section 4, sample 1 (59 words) and sample 2 (61 words), the inputs.
S1 = ("Our team reviewed last quarter's support tickets and found that most delays came from "
      "unclear handoffs between the billing and onboarding groups. We will introduce a shared "
      "checklist next month, so every case has one named owner until it is closed. This should "
      "reduce repeat contacts, although we expect a short adjustment period while people learn "
      "the new process.")
S2 = ("In a 2021 survey of 1,204 small retailers, 38% reported that late supplier payments were "
      "their main cash-flow risk (Smith & Lee, 2022). Firms with fewer than 10 employees were twice "
      "as likely to report this problem as firms with 50 or more. However, the survey did not "
      "measure payment terms directly, so the result shows an association, not a cause.")


def checks(before, after):
    return {r["check"] for r in meaning_check(before, after)}


def test_the_checks_are_the_ones_the_brief_names():
    assert set(CHECKS) == {"numbers", "dates", "protected", "negation", "certainty",
                           "connectives", "who", "added-filler"}


def test_a_clearer_rewrite_that_keeps_the_meaning_passes():
    after = ("Our team reviewed last quarter's support tickets. Most delays came from unclear "
             "handoffs between the billing and onboarding groups.")
    before = S1.split(" We will")[0]
    assert meaning_check(before, after) == []


def test_every_reason_says_which_check_and_why_in_one_line():
    (r, *_) = meaning_check("We ship 3 builds.", "We ship 4 builds.")
    assert r["check"] == "numbers" and "3" in r["why"] and "4" in r["why"] and "\n" not in r["why"]


# --- numbers and amounts (study 3: "no documented number mask", numbers survive by accident) ---


def test_a_changed_or_rounded_number_is_blocked():
    assert "numbers" in checks(S2, S2.replace("1,204", "about 1,200"))
    assert "numbers" in checks(S2, S2.replace("38%", "nearly two in five"))
    assert "numbers" in checks(S2, S2.replace("twice as likely", "more likely"))


def test_the_same_numbers_written_differently_pass():
    assert "numbers" not in checks(S2, S2.replace("1,204", "1204").replace("38%", "38 percent"))


# --- dates (sample 1 "last quarter", "next month"; sample 2 "a 2021 survey") ----------------


def test_a_changed_or_dropped_date_is_blocked():
    assert "dates" in checks(S2, S2.replace("In a 2021 survey", "In a recent survey"))
    assert "dates" in checks(S1, S1.replace("next month", "soon"))
    assert "dates" in checks(S1, S1.replace("last quarter's", "recent"))


def test_a_date_kept_in_a_reworded_sentence_passes():
    before = "We will introduce a shared checklist next month."
    assert "dates" not in checks(before, "Next month, we will introduce a shared checklist.")


# --- protected spans (2.2 and 7.2: citation insertion; 3: quotes, code, placeholders) ------


def test_an_added_or_altered_citation_is_blocked():
    assert "protected" in checks(S2, S2.replace("(Smith & Lee, 2022)", "(Smith and Lee, 2022)"))
    added = S2.replace("as firms with 50 or more.", "as firms with 50 or more (Vaswani et al., 2017).")
    assert "protected" in checks(S2, added)


def test_quotes_code_and_placeholders_must_survive_verbatim():
    assert "protected" in checks('Rūta said "ship it Friday".', 'Rūta said "ship it on Friday".')
    assert "protected" in checks("Run `make test` first.", "Run `make tests` first.")
    assert "protected" in checks("Hello {client_name}, thanks.", "Hello client, thanks.")
    assert "protected" not in checks('Rūta said "ship it Friday".', 'Rūta wrote: "ship it Friday".')


# --- negation (sample 2: "did not measure ... an association, not a cause") ----------------


def test_a_dropped_negation_is_blocked():
    assert "negation" in checks(S2, S2.replace("did not measure", "measured"))
    assert "negation" in checks(S2, S2.replace("an association, not a cause", "an association and a cause"))


def test_a_contraction_is_not_a_negation_change():
    # The study recorded "did not" -> "didn't" in both runs as meaning-preserving.
    assert "negation" not in checks(S2, S2.replace("did not", "didn't"))


# --- certainty (2.2: hedges that weaken or strengthen; 5: "suggests" became "confirms") ----


def test_a_certainty_change_is_blocked():
    assert "certainty" in checks(S1, S1.replace("This should reduce", "This will reduce"))
    assert "certainty" in checks("The data suggests a link.", "The data confirms a link.")
    assert "certainty" in checks("Evidently, it failed.", "Ostensibly, it failed.")
    assert "certainty" in checks("You must sign it.", "You may sign it.")


def test_a_contracted_will_is_still_will():
    assert "certainty" not in checks("We will ship.", "We'll ship.")


# --- cause and contrast (sample 1: the purpose "so" cut loose, "then again", "while") -----


def test_a_new_contrast_or_a_lost_link_is_blocked():
    cut = S1.replace("next month, so every case has", "next month. Then again, every case has")
    assert "connectives" in checks(S1, cut)  # "so" (purpose) lost, "then again" (contrast) added
    dropped_while = S1.replace("period while people learn the new process.",
                               "period. People learn the new process these days.")
    assert "connectives" in checks(S1, dropped_while)
    assert "connectives" in checks("We ship because tests pass.", "We ship and tests pass.")


def test_fixing_the_not_x_but_y_tell_keeps_both_claims_or_is_blocked():
    # The linter flags "not X but Y"; its "but" corrects, it does not contrast two claims.
    before = "This is not a rewrite but a cleanup."
    assert meaning_check(before, "This is a cleanup, not a rewrite.") == []
    assert "negation" in checks(before, "This is a cleanup.")  # "not a rewrite" was a claim too
    # Recorded by the first real run (STATUS.md, 2026-12-11): a comma inside X was blocked.
    real = "It must stay under 90 seconds — not as a nice-to-have, but as a hard limit — so we act."
    fixed = "It must stay under 90 seconds as a hard limit, not a nice-to-have, so we act."
    assert meaning_check(real, fixed) == []
    # A "but" that opens a new clause is a real contrast, even after a "not".
    assert "connectives" in checks("It did not crash, but it was slow.", "It did not crash and it was slow.")
    assert "connectives" in checks("It did not crash but it was slow.", "It did not crash and it was slow.")


def test_a_contrast_word_swapped_for_another_contrast_word_passes():
    assert "connectives" not in checks(S2, S2.replace("However, the survey", "Yet the survey"))


# --- who does what (sample 1: "We will introduce" turned passive; "by this") -------------


def test_a_passive_that_hides_who_acts_is_blocked():
    before = "We will introduce a shared checklist next month."
    assert "who" in checks(before, "A shared checklist is going to be introduced next month.")
    assert "who" in checks("This should reduce repeat contacts.", "Repeat contacts should be reduced by this.")


def test_swapped_people_are_blocked():
    assert "who" in checks("Lukas asked Rūta to review the plan.", "Rūta asked Lukas to review the plan.")
    # A name only at a sentence start is known from the rest of the drafts (the context).
    reasons = meaning_check("Lukas will review the plan.", "Rūta will review the plan.",
                            context="Notes from Lukas and Rūta.")
    assert "who" in {r["check"] for r in reasons}


def test_a_new_sentence_start_word_is_not_mistaken_for_a_person():
    before = "Most delays came from unclear handoffs."
    assert "who" not in checks(before, "Delays mostly came from unclear handoffs.")


def test_the_same_people_doing_the_same_thing_pass():
    assert "who" not in checks("Our team reviewed the tickets.", "We reviewed the tickets.")
    assert "who" not in checks("Lukas asked Rūta to review the plan.", "Lukas asked Rūta to review it.")


# --- added filler or hedges (sample 1 and 2: "broadly speaking", "on the whole", ...) ------


@pytest.mark.parametrize("tail", [", broadly speaking.", ", on the whole.", ", in real-world scenarios."])
def test_an_added_hedge_or_filler_is_blocked(tail):
    assert "added-filler" in checks(S2, S2.replace("(Smith & Lee, 2022).", "(Smith & Lee, 2022)" + tail))


def test_an_added_corporate_word_is_blocked():
    # ASSUMED: a voice rewrite must not add the corporate words the linter flags.
    assert "added-filler" in checks("We use the checklist.", "We leverage the checklist.")


def test_removing_filler_passes():
    assert meaning_check("It's worth noting that the checklist helps.", "The checklist helps.") == []

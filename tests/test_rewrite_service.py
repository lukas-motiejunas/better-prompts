"""The optional voice rewrite: propose (one CLI call, two in Deep), gate, then apply per hunk.

RULES proven here:
- Opt-in: a normal pass never rewrites. A proposal is not a revision.
- Every hunk runs through the meaning gate; a blocked hunk carries its reasons and can never
  be applied, even if a client sends its id.
- Deep adds a meaning audit of the hunks the gate let through (none: no audit call).
- Only accepted hunks go into the new revision; each applied rewrite is one new revision.
"""

import pytest

from better_prompts.engine import FakeEngine
from better_prompts.models import EngineError, Guidance, MeaningAuditRequest, RewriteRequest
from better_prompts.service import apply_rewrite, propose_rewrite, run_pass
from better_prompts.store import Store

# FakeEngine.run_pass returns "# Clean prompt\n\n" + this source. Its rewrite then drops the
# filler and "leverage" (hunk 1, fine), turns "must" into "should" (hunk 2, the gate blocks
# it) and "problem" into "obstacle" (hunk 3, only the Deep audit sees it).
SOURCE = "It's worth noting that we leverage the cache. You must fix it. The problem is the cache."


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "bp.sqlite3")


@pytest.fixture
def fake():
    return FakeEngine()


def _base(store, fake, source=SOURCE):
    sid = store.create_session()
    rid = run_pass(store, fake, session_id=sid, source=source, guidance=Guidance(), instruction="",
                   mode="fast", answers={})
    return sid, rid


def _hunks(rw):
    return [p for p in rw["pieces"] if "id" in p]


def test_a_pass_never_rewrites_on_its_own(store, fake):
    _base(store, fake)
    assert not any(isinstance(c, RewriteRequest) for c in fake.calls)


def test_a_fast_proposal_is_one_call_on_the_draft_with_its_tells_and_no_new_revision(store, fake):
    sid, rid = _base(store, fake)
    draft = store.get_revision(rid)["draft"]
    rw = store.get_rewrite(propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction="short"))
    (call,) = fake.calls[1:]
    assert isinstance(call, RewriteRequest)
    assert (call.draft, call.instruction, call.model, call.effort) == (draft, "short", "haiku", "low")
    assert {t["kind"] for t in call.tells} >= {"filler", "corporate"}
    assert rw["tells"] == list(call.tells)
    assert len(store.list_revisions(sid)) == 1  # a proposal is not a revision
    assert [c["kind"] for c in rw["calls"]] == ["voice"]


def test_each_hunk_carries_the_gate_result(store, fake):
    _, rid = _base(store, fake)
    rw = store.get_rewrite(propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction=""))
    h1, h2, h3 = _hunks(rw)
    assert (h1["before"], h1["after"], h1["blocked"]) == (
        "It's worth noting that we leverage the cache. ", "We use the cache. ", [])
    assert [r["check"] for r in h2["blocked"]] == ["certainty"] and "must" in h2["blocked"][0]["why"]
    assert h3["blocked"] == []  # problem -> obstacle: invisible to the deterministic gate


def test_deep_audits_only_the_hunks_the_gate_let_through_and_blocks_what_it_flags(store, fake):
    _, rid = _base(store, fake)
    rw = store.get_rewrite(propose_rewrite(store, fake, revision_id=rid, mode="deep", instruction=""))
    audit = fake.calls[-1]
    assert isinstance(audit, MeaningAuditRequest) and (audit.model, audit.effort) == ("opus", "high")
    assert [h["id"] for h in audit.hunks] == [1, 3]
    h1, h2, h3 = _hunks(rw)
    assert h1["blocked"] == [] and h1["audit"]
    assert [r["check"] for r in h3["blocked"]] == ["audit"] and "obstacle" in h3["blocked"][0]["why"]
    assert [c["kind"] for c in rw["calls"]] == ["voice", "meaning-audit"]


def test_deep_makes_no_audit_call_when_the_gate_blocked_everything(store, fake):
    _, rid = _base(store, fake, source="You must fix it.")
    rw = store.get_rewrite(propose_rewrite(store, fake, revision_id=rid, mode="deep", instruction=""))
    assert not any(isinstance(c, MeaningAuditRequest) for c in fake.calls)
    assert "no audit call" in rw["audit"]["summary"]


def test_a_failed_audit_keeps_the_proposal_and_says_why(store, fake, monkeypatch):
    monkeypatch.setattr(fake, "run_meaning_audit", lambda req, control=None: (_ for _ in ()).throw(EngineError("judge down")))
    _, rid = _base(store, fake)
    rw = store.get_rewrite(propose_rewrite(store, fake, revision_id=rid, mode="deep", instruction=""))
    assert "judge down" in rw["audit_error"]
    assert _hunks(rw)[2]["blocked"] == []  # ASSUMED: the gate still applies; the page shows the failure


def test_a_hunk_without_a_verdict_is_blocked(store, fake, monkeypatch):
    real = fake.run_meaning_audit

    def drop_last(req, control=None):
        res = real(req, control)
        return res.__class__(verdicts=res.verdicts[:-1], summary=res.summary, stats=res.stats)

    monkeypatch.setattr(fake, "run_meaning_audit", drop_last)
    _, rid = _base(store, fake)
    rw = store.get_rewrite(propose_rewrite(store, fake, revision_id=rid, mode="deep", instruction=""))
    assert "no verdict" in _hunks(rw)[2]["blocked"][0]["why"]


def test_only_accepted_hunks_go_into_one_new_revision(store, fake):
    sid, rid = _base(store, fake)
    base = store.get_revision(rid)
    rw_id = propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction="")
    new_id = apply_rewrite(store, rw_id, accepted=[1])
    new = store.get_revision(new_id)
    assert new["draft"] == base["draft"].replace("It's worth noting that we leverage the cache.", "We use the cache.")
    assert (new["kind"], new["parent_id"], new["source_id"], new["number"]) == ("rewrite", rid, base["source_id"], 2)
    assert new["calls"] == []  # the call's cost stays on the proposal, counted once
    assert any("accepted 1 of 3" in c for c in new["changes"])
    assert store.get_revision(rid)["draft"] == base["draft"]  # nothing replaced
    assert len(fake.calls) == 2  # applying makes no CLI call


def test_a_blocked_hunk_is_refused_even_if_sent(store, fake):
    _, rid = _base(store, fake)
    rw_id = propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction="")
    with pytest.raises(ValueError, match="blocked"):
        apply_rewrite(store, rw_id, accepted=[1, 2])


def test_unknown_or_no_hunks_are_refused(store, fake):
    _, rid = _base(store, fake)
    rw_id = propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction="")
    with pytest.raises(ValueError, match="no hunk 9"):
        apply_rewrite(store, rw_id, accepted=[9])
    with pytest.raises(ValueError, match="at least one"):
        apply_rewrite(store, rw_id, accepted=[])


def test_a_proposal_applies_once_and_only_onto_the_latest_revision(store, fake):
    sid, rid = _base(store, fake)
    rw_id = propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction="")
    apply_rewrite(store, rw_id, accepted=[1])
    with pytest.raises(ValueError, match="already applied"):
        apply_rewrite(store, rw_id, accepted=[3])
    stale = propose_rewrite(store, fake, revision_id=store.latest_revision(sid)["id"], mode="fast", instruction="")
    run_pass(store, fake, session_id=sid, source=SOURCE, guidance=Guidance(), instruction="", mode="fast", answers={})
    with pytest.raises(ValueError, match="latest revision"):
        apply_rewrite(store, stale, accepted=[1])
    with pytest.raises(ValueError, match="latest revision"):
        propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction="")


def test_a_failed_rewrite_stores_nothing(store, fake, monkeypatch):
    monkeypatch.setattr(fake, "run_rewrite", lambda req, control=None: (_ for _ in ()).throw(EngineError("down")))
    _, rid = _base(store, fake)
    with pytest.raises(EngineError):
        propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction="")
    assert store.latest_rewrite_for(rid) is None


def test_the_next_pass_revises_the_applied_draft(store, fake):
    sid, rid = _base(store, fake)
    new_id = apply_rewrite(store, propose_rewrite(store, fake, revision_id=rid, mode="fast", instruction=""),
                           accepted=[1, 3])
    run_pass(store, fake, session_id=sid, source=SOURCE, guidance=Guidance(), instruction="", mode="fast", answers={})
    assert fake.calls[-1].previous_draft == store.get_revision(new_id)["draft"]


def test_open_questions_survive_an_applied_rewrite(store, fake):
    """Seen in the real run's screenshot: r1's open high-stakes question vanished from the
    page after the rewrite revision was applied. Unanswered questions carry over."""
    sid, rid = _base(store, fake)
    base_q = store.get_revision(rid)["questions"]
    assert [q["answer"] for q in base_q] == [None]
    new = store.get_revision(apply_rewrite(store, propose_rewrite(store, fake, revision_id=rid, mode="fast",
                                                                  instruction=""), accepted=[1]))
    assert [(q["text"], q["options"], q["default"], q["stakes"], q["answer"]) for q in new["questions"]] == [
        (q["text"], q["options"], q["default"], q["stakes"], None) for q in base_q]
    # and it can be answered on the new revision, feeding the next pass
    run_pass(store, fake, session_id=sid, source=SOURCE, guidance=Guidance(), instruction="", mode="fast",
             answers={new["questions"][0]["id"]: "Lukas"})
    assert [(a.question, a.answer) for a in fake.calls[-1].answers] == [("Who wrote the reply?", "Lukas")]

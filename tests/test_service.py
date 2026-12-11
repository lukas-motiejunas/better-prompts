"""One pass = store + engine. The core loop rules live here."""

import pytest

from better_prompts.engine import FakeEngine
from better_prompts.models import AuditRequest, EngineError, Guidance, PassRequest
from better_prompts.service import restore_revision, run_pass
from better_prompts.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "bp.sqlite3")


@pytest.fixture
def fake():
    return FakeEngine()


def _pass(store, engine, sid, source="teh reply", **kw):
    base = dict(session_id=sid, source=source, guidance=Guidance(), instruction="", mode="fast", answers={})
    base.update(kw)
    return run_pass(store, engine, **base)


def test_fast_pass_is_one_cli_call_with_the_fast_settings(store, fake):
    sid = store.create_session()
    rid = _pass(store, fake, sid)
    assert len(fake.calls) == 1
    assert (fake.calls[0].model, fake.calls[0].effort) == ("haiku", "low")
    rev = store.get_revision(rid)
    assert rev["mode"] == "fast" and rev["number"] == 1 and rev["draft"].startswith("# Clean prompt")
    assert [c["kind"] for c in rev["calls"]] == ["rewrite"]
    assert rev["audit"] is None


def test_deep_pass_uses_deep_settings_and_audits_the_new_draft_against_the_source(store, fake):
    store.update_settings({"deep_model": "sonnet"})
    sid = store.create_session()
    rid = _pass(store, fake, sid, source='Lukas: "ship it"', mode="deep")
    rewrite, audit = fake.calls
    assert isinstance(rewrite, PassRequest) and (rewrite.model, rewrite.effort) == ("sonnet", "high")
    assert isinstance(audit, AuditRequest)
    rev = store.get_revision(rid)
    assert audit.source == 'Lukas: "ship it"' and audit.draft == rev["draft"]
    assert rev["audit"]["items"][0] == {"kind": "quote", "source_excerpt": '"ship it"', "status": "kept",
                                        "note": "", "draft_excerpt": ""}
    assert [c["kind"] for c in rev["calls"]] == ["rewrite", "audit"]


def test_a_failed_audit_still_keeps_the_revision_and_says_why(store, fake, monkeypatch):
    def boom(req, control=None):
        raise EngineError("audit exploded")

    monkeypatch.setattr(fake, "run_audit", boom)
    sid = store.create_session()
    rev = store.get_revision(_pass(store, fake, sid, mode="deep"))
    assert rev["audit"] is None and "audit exploded" in rev["audit_error"]


def test_a_failed_rewrite_creates_no_revision(store, fake, monkeypatch):
    monkeypatch.setattr(fake, "run_pass", lambda req, control=None: (_ for _ in ()).throw(EngineError("down")))
    sid = store.create_session()
    with pytest.raises(EngineError):
        _pass(store, fake, sid)
    assert store.list_revisions(sid) == []


def test_empty_source_is_refused(store, fake):
    with pytest.raises(ValueError):
        _pass(store, fake, store.create_session(), source="   \n")


def test_unknown_mode_is_refused(store, fake):
    with pytest.raises(ValueError):
        _pass(store, fake, store.create_session(), mode="turbo")


# --- questions and answers feed the next pass ------------------------------------------


def test_an_answer_is_stored_and_fed_to_the_next_pass(store, fake):
    sid = store.create_session()
    r1 = store.get_revision(_pass(store, fake, sid))
    qid = r1["questions"][0]["id"]
    r2 = store.get_revision(_pass(store, fake, sid, answers={qid: "Lukas"}, instruction="move it up"))
    req = fake.calls[-1]
    assert req.previous_draft == r1["draft"]
    assert req.instruction == "move it up"
    assert [(a.question, a.answer) for a in req.answers] == [("Who wrote the reply?", "Lukas")]
    assert store.get_revision(r1["id"])["questions"][0]["answer"] == "Lukas"
    assert r2["questions"] == []  # answered, so the fake stops asking


def test_an_unanswered_low_stakes_question_uses_its_default(store, fake):
    sid = store.create_session()
    _pass(store, fake, sid)
    _pass(store, fake, sid)  # nothing answered explicitly
    assert [(a.question, a.answer) for a in fake.calls[-1].answers] == [("Who wrote the reply?", "unknown")]


def test_an_unanswered_high_stakes_question_is_not_guessed(store, fake, monkeypatch):
    from better_prompts.models import Question

    monkeypatch.setattr(FakeEngine, "QUESTION", Question("Keep the video part?", ["yes", "no"], "yes", "high"))
    sid = store.create_session()
    _pass(store, fake, sid)
    _pass(store, fake, sid)
    assert fake.calls[-1].answers == ()


def test_answers_from_earlier_revisions_carry_forward(store, fake):
    sid = store.create_session()
    r1 = store.get_revision(_pass(store, fake, sid))
    _pass(store, fake, sid, answers={r1["questions"][0]["id"]: "Lukas"})
    _pass(store, fake, sid, instruction="tighten")
    assert [(a.question, a.answer) for a in fake.calls[-1].answers] == [("Who wrote the reply?", "Lukas")]


def test_answers_to_questions_of_an_older_revision_are_refused(store, fake):
    sid = store.create_session()
    old_q = store.get_revision(_pass(store, fake, sid))["questions"][0]["id"]
    _pass(store, fake, sid)
    with pytest.raises(ValueError, match="latest revision"):
        _pass(store, fake, sid, answers={old_q: "Lukas"})


# --- the source and the revisions are never lost ----------------------------------------


def test_editing_the_source_makes_a_new_source_and_keeps_the_old(store, fake):
    sid = store.create_session()
    r1 = store.get_revision(_pass(store, fake, sid, source="first version"))
    r2 = store.get_revision(_pass(store, fake, sid, source="second version"))
    assert store.get_source(r1["source_id"])["text"] == "first version"
    assert store.get_source(r2["source_id"])["text"] == "second version"
    assert fake.calls[-1].source == "second version"


def test_the_draft_is_only_ever_data_never_a_prompt_to_run(store, fake):
    """The app never executes the resulting prompt: across a whole loop the draft reaches
    the engine only as `previous_draft` (to revise) or as the audited `draft`."""
    sid = store.create_session()
    drafts = []
    for i, mode in enumerate(["fast", "fast", "deep"]):
        drafts.append(store.get_revision(_pass(store, fake, sid, mode=mode, instruction=f"step {i}"))["draft"])
    for call in fake.calls:
        if isinstance(call, PassRequest):
            assert call.source == "teh reply"
            assert call.instruction.startswith("step ")
            assert call.previous_draft in (None, *drafts)
        else:
            assert call.draft in drafts


def test_restore_copies_an_old_draft_into_a_new_revision_without_a_cli_call(store, fake):
    sid = store.create_session()
    r1 = store.get_revision(_pass(store, fake, sid))
    _pass(store, fake, sid, instruction="change it")
    calls_before = len(fake.calls)
    r3 = store.get_revision(restore_revision(store, r1["id"]))
    assert len(fake.calls) == calls_before
    assert (r3["number"], r3["kind"], r3["parent_id"], r3["draft"]) == (3, "restore", r1["id"], r1["draft"])
    assert len(store.list_revisions(sid)) == 3  # nothing was replaced
    _pass(store, fake, sid)
    assert fake.calls[-1].previous_draft == r1["draft"]

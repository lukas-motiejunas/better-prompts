"""A cancelled pass or voice rewrite: no revision, no proposal, and a record that it was cancelled.

The kill itself is proven on real process trees in test_running.py; here the engine is a
FakeEngine whose call cancels its own control, standing in for the owner pressing Cancel.
"""

import pytest

from better_prompts.engine import FakeEngine
from better_prompts.models import Guidance
from better_prompts.running import CallControl, Cancelled
from better_prompts.service import propose_rewrite, run_pass
from better_prompts.store import Store


class CancelDuring(FakeEngine):
    """Cancels the run while the named call is in flight (after the earlier calls finished)."""

    def __init__(self, during: str):
        super().__init__()
        self.during = during

    def _begin(self, req, control):
        if control is not None and type(req).__name__ == self.during:
            control.attach(31337)  # a PID the fake "spawned"; the killer below only records it
            control.cancel()
        super()._begin(req, control)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "bp.sqlite3")


def _control():
    killed = []
    c = CallControl(killer=killed.append)
    return c, killed


def _pass(store, engine, sid, control, mode="fast"):
    return run_pass(store, engine, session_id=sid, source="teh source", guidance=Guidance(), instruction="hi",
                    mode=mode, answers={}, control=control)


def test_a_cancelled_fast_pass_makes_no_revision_and_is_recorded(store):
    sid = store.create_session()
    c, killed = _control()
    with pytest.raises(Cancelled):
        _pass(store, CancelDuring("PassRequest"), sid, c)
    assert killed == [31337]
    assert store.list_revisions(sid) == []
    (rec,) = store.list_cancellations(sid)
    assert (rec["kind"], rec["mode"], rec["instruction"], rec["killed_pids"]) == ("pass", "fast", "hi", [31337])
    assert rec["calls"] == [] and rec["source_id"] == store.latest_source(sid)["id"]


def test_a_deep_pass_cancelled_during_its_audit_keeps_no_revision_but_counts_the_paid_rewrite(store):
    """The audit's EngineError handler must not swallow the cancel into an `audit_error`."""
    sid = store.create_session()
    c, _ = _control()
    with pytest.raises(Cancelled):
        _pass(store, CancelDuring("AuditRequest"), sid, c, mode="deep")
    assert store.list_revisions(sid) == []
    (rec,) = store.list_cancellations(sid)
    assert rec["mode"] == "deep" and [x["kind"] for x in rec["calls"]] == ["rewrite"]


def test_a_cancelled_voice_rewrite_makes_no_proposal_and_is_recorded(store):
    sid = store.create_session()
    eng = CancelDuring("RewriteRequest")
    rid = _pass(store, eng, sid, None)
    c, _ = _control()
    with pytest.raises(Cancelled):
        propose_rewrite(store, eng, revision_id=rid, mode="fast", instruction="", control=c)
    assert store.latest_rewrite_for(rid) is None
    (rec,) = store.list_cancellations(sid)
    assert (rec["kind"], rec["revision_id"]) == ("rewrite", rid)


def test_a_pass_without_a_control_still_works(store):
    sid = store.create_session()
    assert _pass(store, FakeEngine(), sid, None)
    assert store.list_cancellations(sid) == []

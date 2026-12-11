"""SQLite storage. Sources, revisions, questions and call records are append-only:
the database itself refuses UPDATE and DELETE on them (triggers), so "the source is never
modified" and "every revision is kept" do not depend on remembering a rule."""

import sqlite3

import pytest

from better_prompts.models import CallStats, Question
from better_prompts.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "bp.sqlite3")


def _rev(store, sid, src, draft="# d", **kw):
    base = dict(session_id=sid, source_id=src, draft=draft, changes=["c"], guidance={"regroup": False},
                instruction="", mode="fast", kind="pass", parent_id=None, questions=[], calls=[])
    base.update(kw)
    return store.add_revision(**base)


@pytest.mark.parametrize("table", ["sources", "revisions", "questions", "calls"])
def test_append_only_tables_refuse_update_and_delete(store, table):
    sid = store.create_session()
    src = store.add_source(sid, "original text")
    rid = _rev(store, sid, src,
               questions=[Question("Q?", ["a", "b"], "a", "low")],
               calls=[CallStats("rewrite", "haiku", "low", 10)])
    assert rid
    with store._lock:  # reach under the API on purpose: this is the last line of defence
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute(f"UPDATE {table} SET id = id")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute(f"DELETE FROM {table}")


def test_identical_source_is_reused_and_a_changed_source_is_a_new_row(store):
    sid = store.create_session()
    a = store.add_source(sid, "text v1")
    assert store.add_source(sid, "text v1") == a
    b = store.add_source(sid, "text v2")
    assert b != a
    assert store.get_source(a)["text"] == "text v1"  # the old one is still intact
    assert store.latest_source(sid)["text"] == "text v2"


def test_revisions_are_numbered_per_session_and_all_kept(store):
    s1, s2 = store.create_session(), store.create_session()
    src1, src2 = store.add_source(s1, "x"), store.add_source(s2, "y")
    r1 = _rev(store, s1, src1, draft="one")
    r2 = _rev(store, s1, src1, draft="two", parent_id=r1)
    r3 = _rev(store, s2, src2, draft="other")
    assert [r["number"] for r in store.list_revisions(s1)] == [1, 2]
    assert store.get_revision(r3)["number"] == 1
    assert store.get_revision(r1)["draft"] == "one"
    assert store.latest_revision(s1)["id"] == r2


def test_questions_answers_and_calls_round_trip(store):
    sid = store.create_session()
    src = store.add_source(sid, "x")
    rid = _rev(
        store, sid, src,
        questions=[Question("Who wrote the reply?", ["unknown", "Lukas"], "unknown", "low", "no name")],
        calls=[CallStats("rewrite", "haiku", "low", 1500, 1400, 0.01, {"output_tokens": 9}),
               CallStats("audit", "opus", "high", 2500, 2400, 0.05, {})],
        audit={"summary": "ok", "items": []},
    )
    rev = store.get_revision(rid)
    q = rev["questions"][0]
    assert q["options"] == ["unknown", "Lukas"] and q["default"] == "unknown" and q["answer"] is None
    store.set_answer(q["id"], "Lukas")
    store.set_answer(q["id"], "unknown")  # answers can change; questions cannot
    assert store.get_revision(rid)["questions"][0]["answer"] == "unknown"
    assert [c["kind"] for c in rev["calls"]] == ["rewrite", "audit"]
    assert rev["calls"][0]["usage"] == {"output_tokens": 9}
    assert rev["cost_usd"] == pytest.approx(0.06)
    assert rev["audit"] == {"summary": "ok", "items": []}


def test_data_survives_reopening_the_file(tmp_path):
    path = tmp_path / "bp.sqlite3"
    s = Store(path)
    sid = s.create_session("Title")
    s.add_source(sid, "kept")
    s.close()
    again = Store(path)
    assert again.latest_source(sid)["text"] == "kept"
    assert again.list_sessions()[0]["title"] == "Title"


def test_settings_have_the_approved_defaults_and_can_change(store):
    assert store.get_settings() == {
        "fast_model": "haiku", "fast_effort": "low",
        "deep_model": "opus", "deep_effort": "high",
    }
    store.update_settings({"deep_model": "sonnet"})
    assert store.get_settings()["deep_model"] == "sonnet"


@pytest.mark.parametrize("bad", [{"fast_model": "--tools"}, {"fast_model": ""},
                                 {"deep_effort": "turbo"}, {"fast_model": "a b"}, {"nope": "x"}])
def test_settings_reject_values_that_could_become_cli_flags_or_are_invalid(store, bad):
    with pytest.raises(ValueError):
        store.update_settings(bad)


# --- voice rewrite proposals and their (single) application -------------------------------


def _rewrite(store, rid, **kw):
    base = dict(revision_id=rid, mode="fast", instruction="", tells=[{"kind": "filler"}], proposed="# new",
                changes=["c"], pieces=[{"id": 1, "before": "# d", "after": "# new", "blocked": []}],
                calls=[CallStats("voice", "haiku", "low", 10, cost_usd=0.25)], audit=None, audit_error=None)
    base.update(kw)
    return store.add_rewrite(**base)


@pytest.mark.parametrize("table", ["rewrites", "rewrite_applications"])
def test_rewrite_tables_are_append_only_too(store, table):
    sid = store.create_session()
    src = store.add_source(sid, "original")
    base = _rev(store, sid, src)
    rw = _rewrite(store, base)
    store.apply_rewrite(rw, accepted=[1], revision=dict(
        session_id=sid, source_id=src, draft="# new", changes=["r"], guidance={}, instruction="",
        mode="fast", kind="rewrite", parent_id=base, questions=[], calls=[]))
    with store._lock:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute(f"UPDATE {table} SET created_at = created_at")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute(f"DELETE FROM {table}")


def test_a_rewrite_round_trips_and_records_its_single_application(store):
    sid = store.create_session()
    src = store.add_source(sid, "original")
    base = _rev(store, sid, src)
    rw = _rewrite(store, base)
    got = store.get_rewrite(rw)
    assert (got["revision_id"], got["proposed"], got["applied"]) == (base, "# new", None)
    assert got["pieces"][0]["after"] == "# new" and got["calls"][0]["cost_usd"] == 0.25
    assert store.latest_rewrite_for(base)["id"] == rw
    rev = dict(session_id=sid, source_id=src, draft="# new", changes=["r"], guidance={}, instruction="",
               mode="fast", kind="rewrite", parent_id=base, questions=[], calls=[])
    new_rid = store.apply_rewrite(rw, accepted=[1], revision=rev)
    assert store.get_rewrite(rw)["applied"] == {"revision_id": new_rid, "accepted": [1]}
    assert store.get_revision(new_rid)["kind"] == "rewrite"
    # A second application fails at the database and leaves no orphan revision behind.
    with pytest.raises(sqlite3.IntegrityError):
        store.apply_rewrite(rw, accepted=[1], revision=rev)
    assert len(store.list_revisions(sid)) == 2


def test_session_cost_includes_rewrite_calls(store):
    sid = store.create_session()
    src = store.add_source(sid, "x")
    base = _rev(store, sid, src, calls=[CallStats("rewrite", "haiku", "low", 1, cost_usd=0.5)])
    _rewrite(store, base)
    assert store.session_cost(sid) == pytest.approx(0.75)


# --- cancelled runs -------------------------------------------------------------------------


def _cancel(store, sid, **kw):
    base = dict(session_id=sid, kind="pass", mode="deep", instruction="go", source_id=None, revision_id=None,
                killed_pids=[4242], calls=[CallStats("rewrite", "opus", "high", 900, cost_usd=0.07)], wall_ms=1500)
    base.update(kw)
    return store.add_cancellation(**base)


def test_a_cancelled_run_is_recorded_with_its_pids_and_paid_calls(store):
    sid = store.create_session()
    src = store.add_source(sid, "x")
    _cancel(store, sid, source_id=src)
    (c,) = store.list_cancellations(sid)
    assert (c["kind"], c["mode"], c["instruction"], c["source_id"]) == ("pass", "deep", "go", src)
    assert c["killed_pids"] == [4242] and c["wall_ms"] == 1500
    assert c["calls"][0]["kind"] == "rewrite" and c["cost_usd"] == pytest.approx(0.07)
    assert store.list_cancellations(store.create_session()) == []
    # The finished call cost money, so the session total counts it.
    assert store.session_cost(sid) == pytest.approx(0.07)


def test_cancellations_are_append_only(store):
    sid = store.create_session()
    _cancel(store, sid)
    with store._lock:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute("UPDATE cancellations SET mode = 'fast'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute("DELETE FROM cancellations")


# --- renaming and soft-deleting sessions ----------------------------------------------------


class Clock:
    def __init__(self):
        from datetime import datetime, timezone

        self.t = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        from datetime import timedelta

        self.t += timedelta(**kw)


@pytest.fixture
def clocked(tmp_path):
    clock = Clock()
    return Store(tmp_path / "bp.sqlite3", clock=clock), clock


def test_a_session_can_be_renamed_and_an_empty_name_falls_back_to_the_first_line(store):
    sid = store.create_session()
    store.add_source(sid, "\n  First line here\nmore")
    assert store.list_sessions()[0]["title"] == "First line here"
    store.rename_session(sid, "  Video export brief  ")
    (s,) = store.list_sessions()
    assert (s["title"], s["named"]) == ("Video export brief", True)
    assert store.get_session(sid)["title"] == "Video export brief"
    store.rename_session(sid, "   ")
    assert (store.list_sessions()[0]["title"], store.list_sessions()[0]["named"]) == ("First line here", False)


@pytest.mark.parametrize("bad", ["x" * 121, 5, None])
def test_a_bad_session_name_is_refused(store, bad):
    sid = store.create_session()
    with pytest.raises(ValueError):
        store.rename_session(sid, bad)
    with pytest.raises(LookupError):
        store.rename_session(999, "ok")


def test_deleting_a_session_hides_it_but_keeps_every_row(clocked):
    store, clock = clocked
    keep, gone = store.create_session(), store.create_session()
    src = store.add_source(gone, "text")
    rid = _rev(store, gone, src)
    store.delete_session(gone)
    assert [s["id"] for s in store.list_sessions()] == [keep]
    assert not store.session_exists(gone) and store.session_exists(keep)
    assert store.get_revision(rid)["draft"] == "# d"  # soft: the data is all still there
    (d,) = store.list_deleted_sessions()
    assert d["id"] == gone and d["title"] == "text"
    assert d["deleted_at"] == "2026-12-11T12:00:00+00:00"
    assert d["restorable_until"] == "2026-12-18T12:00:00+00:00"
    with pytest.raises(ValueError, match="already deleted"):
        store.delete_session(gone)
    with pytest.raises(LookupError):
        store.delete_session(999)


def test_a_deleted_session_is_restorable_for_7_days(clocked):
    store, clock = clocked
    sid = store.create_session()
    store.delete_session(sid)
    clock.advance(days=6, hours=23)
    store.restore_session(sid)
    assert store.session_exists(sid) and store.list_deleted_sessions() == []
    with pytest.raises(ValueError, match="not deleted"):
        store.restore_session(sid)
    # deleted again: the 7 days count from the latest delete
    store.delete_session(sid)
    clock.advance(days=7, seconds=1)
    assert store.list_deleted_sessions() == []
    with pytest.raises(ValueError, match="7 days"):
        store.restore_session(sid)
    assert not store.session_exists(sid)


def test_session_events_are_append_only(store):
    sid = store.create_session()
    store.delete_session(sid)
    with store._lock:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute("UPDATE session_events SET action = 'restore'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._db.execute("DELETE FROM session_events")

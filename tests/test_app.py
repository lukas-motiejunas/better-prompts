"""The web app: the page, the JSON API, and the whole loop driven through HTTP."""

import re

import pytest
from fastapi.testclient import TestClient

from better_prompts.app import create_app
from better_prompts.engine import FakeEngine
from better_prompts.models import EngineError
from better_prompts.store import Store

BASE = "http://127.0.0.1:8770"


@pytest.fixture
def fake():
    return FakeEngine()


@pytest.fixture
def client(tmp_path, fake):
    app = create_app(store=Store(tmp_path / "bp.sqlite3"), engine=fake)
    return TestClient(app, base_url=BASE)


def _session(client):
    return client.post("/api/sessions", json={}).json()["id"]


def _run(client, sid, **kw):
    body = {"source": "teh reply", "guidance": {}, "instruction": "", "mode": "fast", "answers": {}}
    body.update(kw)
    return client.post(f"/api/sessions/{sid}/passes", json=body)


# --- the page ------------------------------------------------------------------------


def test_page_has_the_approved_layout(client):
    html = client.get("/").text
    for marker in ['id="source"', 'id="guidance"', 'id="result"', 'id="questions"',
                   'data-tab="rendered"', 'data-tab="raw"', 'data-tab="diff"',
                   'id="chat"', 'id="send"', 'id="deep"', 'id="copy"', 'id="export"',
                   'id="revisions"', "API-equivalent"]:
        assert marker in html, marker
    for box in ["spelling_only", "regroup", "adapt_claude_code", "quotes_exact", "keep_attribution",
                "free_text"]:
        assert f'name="{box}"' in html, box


def test_page_loads_nothing_from_the_network(client):
    html = client.get("/").text
    assert not re.search(r'(src|href)="(https?:)?//', html)
    for asset in re.findall(r'(?:src|href)="(/static/[^"]+)"', html):
        assert client.get(asset).status_code == 200, asset


def test_page_opens_the_latest_session_or_creates_one(client):
    client.get("/")
    sessions = client.get("/api/sessions").json()
    assert len(sessions) == 1
    client.get("/")
    assert len(client.get("/api/sessions").json()) == 1


# --- the loop through the API ------------------------------------------------------


def test_full_loop_pass_answer_repass_diff_restore_export(client, fake):
    sid = _session(client)

    r1 = _run(client, sid).json()
    assert r1["number"] == 1 and r1["draft"].startswith("# Clean prompt")
    assert "<h1>Clean prompt</h1>" in r1["html"]
    q = r1["questions"][0]
    assert q["text"] == "Who wrote the reply?" and q["default"] == "unknown"

    r2 = _run(client, sid, answers={str(q["id"]): "Lukas"}, instruction="you missed the video").json()
    assert r2["number"] == 2 and "Lukas" in r2["draft"] and "you missed the video" in r2["draft"]
    assert r2["questions"] == []
    assert len(fake.calls) == 2

    diff = client.get(f"/api/revisions/{r2['id']}/diff").json()
    assert "<ins>" in diff["html"] and diff["stats"]["inserted_words"] > 0

    r3 = client.post(f"/api/revisions/{r1['id']}/restore", json={}).json()
    assert r3["number"] == 3 and r3["draft"] == r1["draft"] and r3["kind"] == "restore"

    state = client.get(f"/api/sessions/{sid}").json()
    assert [r["number"] for r in state["revisions"]] == [1, 2, 3]
    assert state["source"] == "teh reply"
    assert state["latest_revision_id"] == r3["id"]

    exp = client.get(f"/api/revisions/{r2['id']}/export")
    assert exp.headers["content-type"].startswith("text/markdown")
    assert "attachment" in exp.headers["content-disposition"] and ".md" in exp.headers["content-disposition"]
    assert exp.content.decode("utf-8") == r2["draft"]


def test_revision_reports_time_cost_and_local_findings(client):
    sid = _session(client)
    rev = _run(client, sid, source='Lukas: "keep the video part"').json()
    call = rev["calls"][0]
    assert {"wall_ms", "cli_duration_ms", "cost_usd", "usage", "model", "effort"} <= set(call)
    assert rev["local_findings"] == []  # the fake keeps the source text verbatim


def test_deep_pass_through_the_api_returns_the_audit(client):
    sid = _session(client)
    rev = _run(client, sid, source='A: "ship it"', mode="deep").json()
    assert rev["mode"] == "deep" and rev["audit"]["items"][0]["status"] == "kept"
    assert [c["kind"] for c in rev["calls"]] == ["rewrite", "audit"]


def test_a_60k_character_source_round_trips(client):
    sid = _session(client)
    big = ("A long line of notes from Lukas and Rūta. " * 1500) + "THE END"
    assert len(big) > 60_000
    rev = _run(client, sid, source=big).json()
    assert rev["draft"].endswith("THE END")
    assert client.get(f"/api/sessions/{sid}").json()["source"] == big


def test_rendered_html_of_a_hostile_draft_is_escaped(client, fake, monkeypatch):
    sid = _session(client)
    rev = _run(client, sid, source="<script>alert(1)</script>").json()
    assert "<script>" not in rev["html"]


# --- errors are messages, not stack traces --------------------------------------------


def test_empty_source_is_a_400_with_a_message(client):
    r = _run(client, _session(client), source="  ")
    assert r.status_code == 400 and "empty" in r.json()["detail"]


def test_engine_failure_is_a_502_with_the_cli_message(client, fake, monkeypatch):
    monkeypatch.setattr(fake, "run_pass", lambda req, control=None: (_ for _ in ()).throw(EngineError("CLI says no")))
    r = _run(client, _session(client))
    assert r.status_code == 502 and "CLI says no" in r.json()["detail"]


def test_unknown_session_and_revision_are_404(client):
    assert _run(client, 999).status_code == 404
    assert client.get("/api/revisions/999").status_code == 404
    assert client.get("/api/revisions/999/export").status_code == 404


# --- settings ------------------------------------------------------------------------


def test_settings_round_trip_and_reject_bad_values(client):
    assert client.get("/api/settings").json()["fast_model"] == "haiku"
    assert client.put("/api/settings", json={"deep_model": "sonnet"}).json()["deep_model"] == "sonnet"
    assert client.put("/api/settings", json={"fast_model": "--tools"}).status_code == 400


# --- only this machine's own page may drive the app ------------------------------------


def test_a_foreign_origin_cannot_run_a_pass(client):
    sid = _session(client)
    r = client.post(f"/api/sessions/{sid}/passes", headers={"Origin": "https://evil.example"},
                    json={"source": "x", "mode": "fast"})
    assert r.status_code == 403


def test_a_foreign_host_header_is_refused(client):
    assert client.get("/api/sessions", headers={"Host": "evil.example:8770"}).status_code == 403


def test_writes_must_be_json(client):
    sid = _session(client)
    r = client.post(f"/api/sessions/{sid}/passes", data={"source": "x"})
    assert r.status_code == 415


# --- the optional voice rewrite through the API ------------------------------------------

VOICE_SOURCE = "It's worth noting that we leverage the cache. You must fix it. The problem is the cache."


def test_a_revision_carries_its_tell_flags_with_location_and_why(client):
    rev = _run(client, _session(client), source=VOICE_SOURCE).json()
    kinds = {t["kind"] for t in rev["tells"]}
    assert {"filler", "corporate"} <= kinds
    t = next(t for t in rev["tells"] if t["kind"] == "corporate")
    assert (t["line"], t["excerpt"], t["label"]) == (3, "leverage", "Corporate word") and t["why"]
    assert rev["rewrite"] is None  # nothing is rewritten until asked


def test_rewrite_then_apply_only_the_accepted_hunks(client, fake):
    sid = _session(client)
    base = _run(client, sid, source=VOICE_SOURCE).json()
    r = client.post(f"/api/revisions/{base['id']}/rewrites", json={"mode": "deep", "instruction": ""})
    assert r.status_code == 201
    rw = r.json()
    assert [h["id"] for h in rw["hunks"]] == [1, 2, 3]
    h1, h2, h3 = rw["hunks"]
    assert h1["blocked"] == [] and "<del>" in h1["diff_html"] and "<ins>" in h1["diff_html"]
    assert h2["blocked"][0]["check"] == "certainty" and h3["blocked"][0]["check"] == "audit"
    assert rw["applied"] is None and [c["kind"] for c in rw["calls"]] == ["voice", "meaning-audit"]
    # the proposal is shown with its base revision, and no revision was added yet
    assert client.get(f"/api/revisions/{base['id']}").json()["rewrite"]["id"] == rw["id"]
    assert len(client.get(f"/api/sessions/{sid}").json()["revisions"]) == 1

    assert client.post(f"/api/rewrites/{rw['id']}/apply", json={"accepted": [1, 2]}).status_code == 400
    new = client.post(f"/api/rewrites/{rw['id']}/apply", json={"accepted": [1]})
    assert new.status_code == 201
    new = new.json()
    assert new["kind"] == "rewrite" and new["number"] == 2 and new["is_latest"]
    assert "We use the cache." in new["draft"] and "You must fix it." in new["draft"]
    assert new["from_rewrite"] == rw["id"]
    assert client.get(f"/api/rewrites/{rw['id']}").json()["applied"]["revision_id"] == new["id"]
    assert client.post(f"/api/rewrites/{rw['id']}/apply", json={"accepted": [1]}).status_code == 400


def test_rewrite_errors_are_messages(client, fake, monkeypatch):
    sid = _session(client)
    base = _run(client, sid, source=VOICE_SOURCE).json()
    assert client.post("/api/revisions/999/rewrites", json={"mode": "fast"}).status_code == 404
    assert client.get("/api/rewrites/999").status_code == 404
    assert client.post("/api/rewrites/999/apply", json={"accepted": [1]}).status_code == 404
    assert client.post(f"/api/revisions/{base['id']}/rewrites", json={"mode": "turbo"}).status_code == 400
    assert client.post("/api/rewrites/1/apply", json={"accepted": "1"}).status_code == 400
    assert client.post("/api/rewrites/1/apply", json={"accepted": [True]}).status_code == 400
    monkeypatch.setattr(fake, "run_rewrite", lambda req, control=None: (_ for _ in ()).throw(EngineError("CLI says no")))
    r = client.post(f"/api/revisions/{base['id']}/rewrites", json={"mode": "fast"})
    assert r.status_code == 502 and "CLI says no" in r.json()["detail"]


def test_a_hostile_draft_is_escaped_in_the_hunk_diff(client):
    sid = _session(client)
    base = _run(client, sid, source="<script>alert(1)</script> We leverage it.").json()
    rw = client.post(f"/api/revisions/{base['id']}/rewrites", json={"mode": "fast"}).json()
    assert rw["hunks"] and all("<script>" not in h["diff_html"] for h in rw["hunks"])
    assert "&lt;script&gt;" in "".join(h["diff_html"] for h in rw["hunks"])


def test_a_foreign_origin_cannot_rewrite_or_apply(client):
    sid = _session(client)
    base = _run(client, sid, source=VOICE_SOURCE).json()
    evil = {"Origin": "https://evil.example"}
    assert client.post(f"/api/revisions/{base['id']}/rewrites", headers=evil, json={"mode": "fast"}).status_code == 403
    assert client.post("/api/rewrites/1/apply", headers=evil, json={"accepted": [1]}).status_code == 403


# --- cancelling a running pass ------------------------------------------------------------


def _wait(cond, timeout=10.0):
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _in_thread(fn):
    import threading

    box = {}
    th = threading.Thread(target=lambda: box.update(r=fn()), daemon=True)
    th.start()
    return th, box


def test_cancel_a_running_pass_through_the_api(tmp_path):
    client = TestClient(create_app(store=Store(tmp_path / "bp.sqlite3"), engine=FakeEngine(delay_s=30)), base_url=BASE)
    sid = _session(client)
    assert client.get(f"/api/sessions/{sid}").json()["running"] is None
    th, box = _in_thread(lambda: _run(client, sid, mode="deep", instruction="go"))
    assert _wait(lambda: client.get(f"/api/sessions/{sid}").json()["running"]), "the pass never showed as running"
    running = client.get(f"/api/sessions/{sid}").json()["running"]
    assert (running["kind"], running["mode"]) == ("pass", "deep")

    # One run per session: a second pass is refused while the first runs.
    assert _run(client, sid).status_code == 409
    r = client.post(f"/api/sessions/{sid}/cancel", json={})
    assert r.status_code == 200 and r.json()["cancelled"] is True
    th.join(10)
    assert not th.is_alive()
    assert box["r"].status_code == 409 and "Cancelled" in box["r"].json()["detail"]

    state = client.get(f"/api/sessions/{sid}").json()
    assert state["running"] is None and state["revisions"] == []
    (c,) = state["cancellations"]
    assert (c["kind"], c["mode"], c["instruction"]) == ("pass", "deep", "go")
    # Nothing left to cancel; the session works again.
    assert client.post(f"/api/sessions/{sid}/cancel", json={}).status_code == 409


def test_cancel_a_running_voice_rewrite(tmp_path):
    slow = FakeEngine()
    client = TestClient(create_app(store=Store(tmp_path / "bp.sqlite3"), engine=slow), base_url=BASE)
    sid = _session(client)
    rid = _run(client, sid).json()["id"]
    slow.delay_s = 30
    th, box = _in_thread(lambda: client.post(f"/api/revisions/{rid}/rewrites", json={"mode": "fast"}))
    assert _wait(lambda: client.get(f"/api/sessions/{sid}").json()["running"])
    assert client.post(f"/api/sessions/{sid}/cancel", json={}).status_code == 200
    th.join(10)
    assert box["r"].status_code == 409
    assert client.get(f"/api/revisions/{rid}").json()["rewrite"] is None
    assert [c["kind"] for c in client.get(f"/api/sessions/{sid}").json()["cancellations"]] == ["rewrite"]


def test_a_foreign_origin_cannot_cancel(client):
    sid = _session(client)
    r = client.post(f"/api/sessions/{sid}/cancel", json={}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert client.post(f"/api/sessions/{sid}/cancel", content=b"x", headers={"Content-Type": "text/plain"}).status_code == 415


# --- revision-to-revision diff --------------------------------------------------------------


def test_diff_between_any_two_revisions(client):
    sid = _session(client)
    r1 = _run(client, sid).json()["id"]
    r2 = _run(client, sid, instruction="add the video part").json()["id"]
    # default: source -> revision, as before
    d = client.get(f"/api/revisions/{r2}/diff").json()
    assert d["from"] == {"kind": "source"} and "<del>teh" in d["html"]
    # r1 -> r2: only the instruction section was added; the fixed typo is not a change any more
    d = client.get(f"/api/revisions/{r2}/diff", params={"against": r1}).json()
    assert d["from"] == {"kind": "revision", "id": r1, "number": 1}
    assert "<ins>" in d["html"] and "add the video part" in d["html"] and "<del>" not in d["html"]
    assert d["stats"]["deleted_words"] == 0 and d["stats"]["inserted_words"] > 0
    # either direction
    d = client.get(f"/api/revisions/{r1}/diff", params={"against": r2}).json()
    assert "<del>" in d["html"] and "<ins>" not in d["html"]


def test_a_revision_diff_is_escaped_and_stays_inside_one_session(client, fake, monkeypatch):
    sid = _session(client)
    r1 = _run(client, sid).json()["id"]
    r2 = _run(client, sid, instruction="<script>alert(1)</script>").json()["id"]
    html = client.get(f"/api/revisions/{r2}/diff", params={"against": r1}).json()["html"]
    assert "<script>" not in html and "&lt;script&gt;" in html
    other = _run(client, _session(client)).json()["id"]
    r = client.get(f"/api/revisions/{r2}/diff", params={"against": other})
    assert r.status_code == 400 and "same session" in r.json()["detail"]
    assert client.get(f"/api/revisions/{r2}/diff", params={"against": 999}).status_code == 404


# --- rename and soft-delete sessions -----------------------------------------------------------


def test_rename_a_session(client):
    sid = _session(client)
    _run(client, sid)
    r = client.patch(f"/api/sessions/{sid}", json={"title": "Video brief"})
    assert r.status_code == 200 and r.json()["title"] == "Video brief"
    assert client.get(f"/api/sessions/{sid}").json()["custom_title"] == "Video brief"
    assert [s["title"] for s in client.get("/api/sessions").json()] == ["Video brief"]
    assert "Video brief" in client.get(f"/?session={sid}").text
    for bad in [{"title": "x" * 121}, {"title": 7}, {}]:
        assert client.patch(f"/api/sessions/{sid}", json=bad).status_code == 400, bad
    assert client.patch("/api/sessions/999", json={"title": "x"}).status_code == 404


def test_delete_needs_confirm_then_hides_the_session_until_restored(client):
    keep, sid = _session(client), _session(client)
    rid = _run(client, sid).json()["id"]
    # no confirm: refused, nothing changes
    r = client.request("DELETE", f"/api/sessions/{sid}", json={})
    assert r.status_code == 400 and "confirm" in r.json()["detail"].lower()
    assert client.get(f"/api/sessions/{sid}").status_code == 200

    r = client.request("DELETE", f"/api/sessions/{sid}", json={"confirm": True})
    assert r.status_code == 200 and r.json()["restorable_until"]
    assert [s["id"] for s in client.get("/api/sessions").json()] == [keep]
    # gone from every endpoint: state, passes, its revisions; the page falls back to another session
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    assert _run(client, sid).status_code == 404
    for path in [f"/api/revisions/{rid}", f"/api/revisions/{rid}/diff", f"/api/revisions/{rid}/export"]:
        assert client.get(path).status_code == 404, path
    assert client.post(f"/api/revisions/{rid}/restore", json={}).status_code == 404
    assert client.post(f"/api/revisions/{rid}/rewrites", json={}).status_code == 404
    assert client.get(f"/?session={sid}", follow_redirects=False).status_code in (302, 307)
    (d,) = client.get("/api/deleted-sessions").json()
    assert d["id"] == sid and d["restorable_until"] == r.json()["restorable_until"]

    r = client.post(f"/api/sessions/{sid}/restore", json={})
    assert r.status_code == 200
    assert client.get(f"/api/revisions/{rid}").json()["draft"].startswith("# Clean prompt")
    assert client.get("/api/deleted-sessions").json() == []
    assert client.post(f"/api/sessions/{sid}/restore", json={}).status_code == 400  # not deleted
    assert client.post("/api/sessions/999/restore", json={}).status_code == 404


def test_a_session_cannot_be_deleted_while_a_pass_runs_in_it(tmp_path):
    client = TestClient(create_app(store=Store(tmp_path / "bp.sqlite3"), engine=FakeEngine(delay_s=30)), base_url=BASE)
    sid = _session(client)
    th, box = _in_thread(lambda: _run(client, sid))
    assert _wait(lambda: client.get(f"/api/sessions/{sid}").json()["running"])
    r = client.request("DELETE", f"/api/sessions/{sid}", json={"confirm": True})
    assert r.status_code == 409
    client.post(f"/api/sessions/{sid}/cancel", json={})
    th.join(10)


def test_a_foreign_origin_cannot_rename_or_delete(client):
    sid = _session(client)
    evil = {"Origin": "http://evil.example"}
    assert client.patch(f"/api/sessions/{sid}", json={"title": "x"}, headers=evil).status_code == 403
    assert client.request("DELETE", f"/api/sessions/{sid}", json={"confirm": True}, headers=evil).status_code == 403
    assert client.request("DELETE", f"/api/sessions/{sid}", content=b"{}").status_code == 415

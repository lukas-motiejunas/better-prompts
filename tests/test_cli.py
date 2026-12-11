"""`better-prompts serve`: loopback only, port 8770, real engine unless --fake."""

import pytest

from better_prompts import cli
from better_prompts.engine import ClaudeCliEngine, FakeEngine


@pytest.fixture
def captured(monkeypatch):
    seen = {}

    def fake_run(app, **kw):
        seen["app"] = app
        seen["kw"] = kw

    monkeypatch.setattr("uvicorn.run", fake_run)
    monkeypatch.setattr(cli, "create_app", lambda **kw: seen.setdefault("create", kw) or "APP")
    return seen


def test_serve_binds_loopback_on_port_8770_with_the_real_engine(captured, tmp_path):
    cli.main(["serve", "--db", str(tmp_path / "x.sqlite3")])
    assert captured["kw"]["host"] == "127.0.0.1"
    assert captured["kw"]["port"] == 8770
    assert isinstance(captured["create"]["engine"], ClaudeCliEngine)
    assert (tmp_path / "x.sqlite3").exists()


def test_serve_fake_uses_the_fake_engine_and_port_can_change(captured, tmp_path):
    cli.main(["serve", "--fake", "--port", "8771", "--db", str(tmp_path / "x.sqlite3")])
    assert isinstance(captured["create"]["engine"], FakeEngine)
    assert captured["kw"]["port"] == 8771


def test_there_is_no_way_to_bind_another_interface(captured, tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["serve", "--host", "0.0.0.0", "--db", str(tmp_path / "x.sqlite3")])


def test_budget_cap_reaches_the_engine(captured, tmp_path):
    cli.main(["serve", "--max-budget-usd", "0.5", "--db", str(tmp_path / "x.sqlite3")])
    assert captured["create"]["engine"].max_budget_usd == 0.5

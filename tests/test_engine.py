"""ClaudeCliEngine builds a safe, verified CLI call; FakeEngine is deterministic.

No test here spawns the real CLI: ClaudeCliEngine takes an injectable `runner`, and the
conftest guard would raise if anything tried.
"""

import json
import os
import re
from pathlib import Path

import pytest

from better_prompts.engine import ClaudeCliEngine, FakeEngine
from better_prompts.models import AuditRequest, EngineError, Guidance, PassRequest
from better_prompts.prompting import AUDIT_SYSTEM_PROMPT, PASS_SYSTEM_PROMPT

HELP = (Path(__file__).parent / "fixtures" / "claude_help.txt").read_text(encoding="utf-8")

OK_PAYLOAD = {
    "draft": "# Clean prompt",
    "questions": [
        {"question": "Who wrote the reply?", "options": ["unknown", "Lukas"],
         "default": "unknown", "stakes": "low"}
    ],
    "changes": ["fixed typos"],
}


def cli_json(structured=OK_PAYLOAD, result="", **extra):
    out = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "duration_ms": 4321,
        "result": result,
        "total_cost_usd": 0.0123,
        "usage": {"input_tokens": 1200, "output_tokens": 300},
    }
    if structured is not None:
        out["structured_output"] = structured
    out.update(extra)
    return json.dumps(out)


class Recorder:
    """A fake runner: records each call, checks the working directory, returns canned output."""

    def __init__(self, stdout=None, returncode=0, stderr="", exc=None):
        self.calls = []
        self.stdout = cli_json() if stdout is None else stdout
        self.returncode, self.stderr, self.exc = returncode, stderr, exc

    def __call__(self, argv, *, input, cwd, timeout, env, control=None):
        self.calls.append(
            {"argv": argv, "input": input, "cwd": cwd, "timeout": timeout, "env": env, "control": control,
             "cwd_existed": os.path.isdir(cwd), "cwd_listing": os.listdir(cwd)}
        )
        if self.exc:
            raise self.exc
        return self.returncode, self.stdout, self.stderr


def req(source="helo wrold", **kw):
    return PassRequest(source=source, guidance=Guidance(), model="haiku", effort="low", **kw)


def engine(runner):
    return ClaudeCliEngine(runner=runner, executable="claude")


def _after(argv, flag):
    return argv[argv.index(flag) + 1]


# --- the call is print-mode, tool-less, schema-bound -----------------------------------


def test_one_pass_is_exactly_one_cli_call():
    r = Recorder()
    engine(r).run_pass(req())
    assert len(r.calls) == 1


def test_argv_uses_print_mode_json_schema_model_and_effort():
    r = Recorder()
    engine(r).run_pass(req())
    argv = r.calls[0]["argv"]
    assert argv[0] == "claude"
    assert "-p" in argv
    assert _after(argv, "--output-format") == "json"
    assert _after(argv, "--model") == "haiku"
    assert _after(argv, "--effort") == "low"
    assert json.loads(_after(argv, "--json-schema"))["required"] == ["draft", "questions", "changes"]
    assert _after(argv, "--system-prompt") == PASS_SYSTEM_PROMPT


def test_all_tools_and_customisations_are_disabled():
    r = Recorder()
    engine(r).run_pass(req())
    argv = r.calls[0]["argv"]
    assert _after(argv, "--tools") == ""  # "" = no built-in tools at all
    for flag in ["--safe-mode", "--strict-mcp-config", "--disable-slash-commands",
                 "--no-session-persistence"]:
        assert flag in argv, flag


def test_every_flag_we_pass_exists_in_the_recorded_cli_help():
    r = Recorder()
    ClaudeCliEngine(runner=r, executable="claude", max_budget_usd=1.5).run_pass(req())
    flags = [a for a in r.calls[0]["argv"] if a.startswith("-") and not a.startswith("---")]
    for flag in flags:
        assert re.search(rf"(^|[\s,]){re.escape(flag)}([\s,]|$)", HELP, re.M), f"{flag} not in claude --help"


def test_budget_cap_is_passed_when_set():
    r = Recorder()
    ClaudeCliEngine(runner=r, executable="claude", max_budget_usd=1.5).run_pass(req())
    assert _after(r.calls[0]["argv"], "--max-budget-usd") == "1.5"


def test_the_source_goes_through_stdin_not_the_command_line():
    big = "word " * 12_000 + "THE-END"  # 60k characters, over Windows' 32k command-line limit
    r = Recorder()
    engine(r).run_pass(req(source=big))
    call = r.calls[0]
    assert "THE-END" in call["input"]
    assert not any("THE-END" in a for a in call["argv"])
    assert sum(len(a) + 3 for a in call["argv"]) < 32_000


def test_runs_in_an_empty_temp_directory_that_is_removed_afterwards():
    r = Recorder()
    engine(r).run_pass(req())
    call = r.calls[0]
    assert call["cwd_existed"] and call["cwd_listing"] == []
    assert not os.path.exists(call["cwd"])
    assert Path(call["cwd"]).resolve() != Path.cwd().resolve()


def test_the_child_does_not_inherit_a_parent_claude_code_session(monkeypatch):
    """Started from a Claude Code terminal, the server inherits that session's variables.
    They must not reach the pass (CLAUDE_EFFORT could override --effort; the messaging
    socket/token would tie the pass to the outer session). Auth variables must survive."""
    parent = {
        "CLAUDECODE": "1", "CLAUDE_EFFORT": "max", "CLAUDE_PID": "123",
        "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_ENTRYPOINT": "cli",
        "CLAUDE_CODE_MESSAGING_SOCKET": "x", "CLAUDE_CODE_MESSAGING_TOKEN": "t",
        "ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "o", "CLAUDE_CONFIG_DIR": "c",
        "CLAUDE_CODE_USE_BEDROCK": "1", "PATH": "p",
    }
    for k, v in parent.items():
        monkeypatch.setenv(k, v)
    r = Recorder()
    engine(r).run_pass(req())
    env = r.calls[0]["env"]
    for gone in ["CLAUDECODE", "CLAUDE_EFFORT", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID",
                 "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT",
                 "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN"]:
        assert gone not in env, gone
    for kept in ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR",
                 "CLAUDE_CODE_USE_BEDROCK", "PATH"]:
        assert env[kept] == parent[kept], kept


# --- reading the CLI's JSON ------------------------------------------------------------


def test_parses_structured_output_cost_usage_and_duration():
    res = engine(Recorder()).run_pass(req())
    assert res.draft == "# Clean prompt"
    assert res.questions[0].default == "unknown"
    assert res.changes == ["fixed typos"]
    assert res.stats.cost_usd == pytest.approx(0.0123)
    assert res.stats.usage["output_tokens"] == 300
    assert res.stats.cli_duration_ms == 4321
    assert res.stats.kind == "rewrite" and res.stats.model == "haiku"


def test_falls_back_to_json_in_the_result_text_even_inside_a_code_fence():
    text = "```json\n" + json.dumps(OK_PAYLOAD) + "\n```"
    res = engine(Recorder(stdout=cli_json(structured=None, result=text))).run_pass(req())
    assert res.draft == "# Clean prompt"
    assert res.stats.payload_field == "result"


def test_records_that_the_payload_came_from_structured_output():
    assert engine(Recorder()).run_pass(req()).stats.payload_field == "structured_output"


@pytest.mark.parametrize(
    "runner, match",
    [
        (Recorder(returncode=1, stdout="", stderr="auth failed"), "auth failed"),
        (Recorder(stdout=cli_json(is_error=True, result="budget exceeded")), "budget exceeded"),
        (Recorder(stdout="not json at all"), "not JSON"),
        (Recorder(stdout=cli_json(structured=None, result="sorry, no json")), "draft"),
        (Recorder(exc=TimeoutError()), "timed out"),
    ],
)
def test_failures_become_engine_errors(runner, match):
    with pytest.raises(EngineError, match=match):
        engine(runner).run_pass(req())


def test_missing_executable_is_a_clear_engine_error(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(EngineError, match="not found"):
        ClaudeCliEngine(runner=Recorder()).run_pass(req())


def test_audit_uses_the_audit_prompt_and_schema():
    payload = {"summary": "ok", "items": [
        {"kind": "quote", "source_excerpt": "\"x\"", "status": "kept"}]}
    r = Recorder(stdout=cli_json(structured=payload))
    res = engine(r).run_audit(AuditRequest(source="S", draft="D", model="opus", effort="high"))
    argv = r.calls[0]["argv"]
    assert _after(argv, "--system-prompt") == AUDIT_SYSTEM_PROMPT
    assert _after(argv, "--model") == "opus" and _after(argv, "--effort") == "high"
    assert res.items[0].status == "kept" and res.stats.kind == "audit"


# --- FakeEngine ------------------------------------------------------------------------


def test_fake_engine_is_deterministic_and_records_calls():
    fake = FakeEngine()
    a = fake.run_pass(req(source="teh reply"))
    b = fake.run_pass(req(source="teh reply"))
    assert a.draft == b.draft and a.questions == b.questions
    assert len(fake.calls) == 2


def test_fake_engine_asks_until_answered_and_echoes_the_instruction():
    from better_prompts.models import Answer

    fake = FakeEngine()
    first = fake.run_pass(req(source="the reply"))
    assert [q.text for q in first.questions] == ["Who wrote the reply?"]
    second = fake.run_pass(
        req(source="the reply", previous_draft=first.draft, instruction="move it up",
            answers=(Answer("Who wrote the reply?", "Lukas"),))
    )
    assert second.questions == []
    assert "move it up" in second.draft and "Lukas" in second.draft


def test_fake_audit_marks_quotes_kept_or_missing():
    fake = FakeEngine()
    res = fake.run_audit(AuditRequest(source='He said "ship it" and "wait"', draft='"ship it"',
                                      model="opus", effort="high"))
    by_quote = {i.source_excerpt: i.status for i in res.items}
    assert by_quote == {'"ship it"': "kept", '"wait"': "missing"}


# --- the optional voice rewrite and its meaning audit -----------------------------------


def _rw_req(draft="We leverage it.", **kw):
    from better_prompts.models import RewriteRequest

    return RewriteRequest(draft=draft, tells=(), model="haiku", effort="low", **kw)


def _ma_req():
    from better_prompts.models import MeaningAuditRequest

    return MeaningAuditRequest(hunks=({"id": 1, "before": "a", "after": "b"},), model="opus", effort="high")


REWRITE_OK = {"draft": "We use it.", "changes": ["plain words"]}
AUDIT_OK = {"summary": "1 hunk", "verdicts": [{"hunk": 1, "verdict": "same", "reason": "same claim"}]}


def test_one_rewrite_is_one_tool_less_cli_call_with_the_voice_prompt():
    from better_prompts.prompting import REWRITE_SCHEMA, VOICE_SYSTEM_PROMPT

    r = Recorder(stdout=cli_json(structured=REWRITE_OK))
    res = engine(r).run_rewrite(_rw_req())
    (call,) = r.calls
    argv = call["argv"]
    assert _after(argv, "--system-prompt") == VOICE_SYSTEM_PROMPT
    assert json.loads(_after(argv, "--json-schema")) == REWRITE_SCHEMA
    assert _after(argv, "--tools") == ""
    for flag in ["-p", "--safe-mode", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"]:
        assert flag in argv, flag
    assert (res.draft, res.changes, res.stats.kind) == ("We use it.", ["plain words"], "voice")


def test_the_rewritten_draft_goes_through_stdin_not_the_command_line():
    big = "word " * 12_000 + "THE-END"
    r = Recorder(stdout=cli_json(structured=REWRITE_OK))
    engine(r).run_rewrite(_rw_req(draft=big))
    assert "THE-END" in r.calls[0]["input"] and not any("THE-END" in a for a in r.calls[0]["argv"])


def test_one_meaning_audit_is_one_cli_call_with_its_own_prompt_and_schema():
    from better_prompts.prompting import MEANING_AUDIT_SCHEMA, MEANING_AUDIT_SYSTEM_PROMPT

    r = Recorder(stdout=cli_json(structured=AUDIT_OK))
    res = engine(r).run_meaning_audit(_ma_req())
    (call,) = r.calls
    assert _after(call["argv"], "--system-prompt") == MEANING_AUDIT_SYSTEM_PROMPT
    assert json.loads(_after(call["argv"], "--json-schema")) == MEANING_AUDIT_SCHEMA
    assert _after(call["argv"], "--tools") == ""
    assert res.verdicts[0].same and res.stats.kind == "meaning-audit"


def test_rewrite_and_audit_flags_exist_in_the_recorded_cli_help():
    for run, payload, request in [("run_rewrite", REWRITE_OK, _rw_req()), ("run_meaning_audit", AUDIT_OK, _ma_req())]:
        r = Recorder(stdout=cli_json(structured=payload))
        getattr(ClaudeCliEngine(runner=r, executable="claude", max_budget_usd=1.5), run)(request)
        for flag in [a for a in r.calls[0]["argv"] if a.startswith("-")]:
            assert re.search(rf"(^|[\s,]){re.escape(flag)}([\s,]|$)", HELP, re.M), flag


def test_a_rewrite_without_a_draft_is_an_engine_error():
    r = Recorder(stdout=cli_json(structured={"changes": []}))
    with pytest.raises(EngineError):
        engine(r).run_rewrite(_rw_req())


def test_fake_rewrite_fixes_tells_and_makes_two_planted_meaning_changes():
    """The fake plants one change the gate must block (must -> should) and one only the
    Deep audit can see (problem -> obstacle), so tests and demos exercise both layers."""
    fake = FakeEngine()
    res = fake.run_rewrite(_rw_req(draft="It's worth noting that we leverage it. You must fix the problem."))
    assert res.draft == "We use it. You should fix the obstacle."
    assert fake.run_rewrite(_rw_req(draft="Plain text.")).draft == "Plain text."
    verdicts = fake.run_meaning_audit(_ma_req().__class__(
        hunks=({"id": 1, "before": "the problem", "after": "the obstacle"},
               {"id": 2, "before": "we leverage it", "after": "we use it"}),
        model="opus", effort="high")).verdicts
    assert [(v.hunk, v.same) for v in verdicts] == [(1, False), (2, True)]


# --- cancelling (tests/test_running.py proves the kill itself on real processes) ---------


def test_the_runner_gets_the_runs_control_so_a_cancel_can_find_the_pid():
    from better_prompts.running import CallControl

    r, c = Recorder(), CallControl()
    engine(r).run_pass(req(), control=c)
    assert r.calls[0]["control"] is c


@pytest.mark.parametrize("run", ["run_pass", "run_audit", "run_rewrite", "run_meaning_audit"])
def test_a_cancelled_run_makes_no_further_cli_call(run):
    from better_prompts.running import CallControl, Cancelled

    requests = {"run_pass": req(), "run_audit": AuditRequest(source="s", draft="d", model="o", effort="high"),
                "run_rewrite": _rw_req(), "run_meaning_audit": _ma_req()}
    r, c = Recorder(), CallControl()
    c.cancel()
    with pytest.raises(Cancelled):
        getattr(engine(r), run)(requests[run], control=c)
    assert r.calls == []


def test_the_fake_engine_can_be_slow_and_stops_when_cancelled():
    import threading
    import time

    from better_prompts.running import CallControl, Cancelled

    fake, c = FakeEngine(delay_s=30), CallControl()
    threading.Timer(0.3, c.cancel).start()
    t0 = time.perf_counter()
    with pytest.raises(Cancelled):
        fake.run_pass(req(), control=c)
    assert time.perf_counter() - t0 < 5
    assert FakeEngine().run_pass(req(), control=CallControl()).draft  # no delay by default

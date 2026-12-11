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

    def __call__(self, argv, *, input, cwd, timeout, env):
        self.calls.append(
            {"argv": argv, "input": input, "cwd": cwd, "timeout": timeout, "env": env,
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

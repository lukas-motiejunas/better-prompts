"""The rewriting engine: one interface, one real implementation, one fake.

    Engine.run_pass(PassRequest)   -> PassResult    (one CLI call)
    Engine.run_audit(AuditRequest) -> AuditResult   (one CLI call; Deep mode only)

ClaudeCliEngine AXIOMS (each pinned by tests/test_engine.py):
- Print mode (`-p`), JSON output, a JSON schema, and our own system prompt.
- No tools: `--tools ""`, plus `--safe-mode` (no CLAUDE.md, hooks, plugins, skills, MCP),
  `--strict-mcp-config` with no MCP config, `--disable-slash-commands` and
  `--no-session-persistence`. Every flag was checked against `claude --help` 2.1.345,
  recorded in tests/fixtures/claude_help.txt; a test fails if we pass one not listed there.
- The prompt (with the possibly 50k+ character source) goes through STDIN. Windows caps a
  command line at 32,767 characters, so the source must never be an argument.
- The working directory is a fresh, empty temp directory, deleted afterwards.
- The child gets the server's environment MINUS any outer Claude Code session's variables
  (see child_env), so starting the server from a Claude Code terminal changes nothing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Protocol

from .checks import extract_quotes
from .models import (
    AuditItem,
    AuditRequest,
    AuditResult,
    CallStats,
    EngineError,
    MeaningAuditRequest,
    MeaningAuditResult,
    MeaningVerdict,
    PassRequest,
    PassResult,
    Question,
    RewriteRequest,
    RewriteResult,
)
from .prompting import (
    AUDIT_SCHEMA,
    AUDIT_SYSTEM_PROMPT,
    MEANING_AUDIT_SCHEMA,
    MEANING_AUDIT_SYSTEM_PROMPT,
    PASS_SCHEMA,
    PASS_SYSTEM_PROMPT,
    REWRITE_SCHEMA,
    VOICE_SYSTEM_PROMPT,
    build_audit_prompt,
    build_meaning_audit_prompt,
    build_pass_prompt,
    build_rewrite_prompt,
    parse_audit_payload,
    parse_meaning_audit_payload,
    parse_pass_payload,
    parse_rewrite_payload,
)


class Engine(Protocol):
    def run_pass(self, req: PassRequest) -> PassResult: ...

    def run_audit(self, req: AuditRequest) -> AuditResult: ...

    # The optional voice rewrite (on request only): one call each.
    def run_rewrite(self, req: RewriteRequest) -> RewriteResult: ...

    def run_meaning_audit(self, req: MeaningAuditRequest) -> MeaningAuditResult: ...


# A runner executes argv with `input` on stdin in `cwd` with `env`, returning
# (returncode, stdout, stderr). It raises TimeoutError on timeout. Injected in tests.
Runner = Callable[..., tuple[int, str, str]]

# Variables a running Claude Code session sets for its own children. Inherited by a pass,
# they could override our flags (CLAUDE_EFFORT) or tie the pass to the outer session
# (messaging socket/token, session ids). Auth and provider variables (ANTHROPIC_API_KEY,
# CLAUDE_CODE_OAUTH_TOKEN, CLAUDE_CODE_USE_BEDROCK, CLAUDE_CONFIG_DIR, ...) are kept.
# Names observed on 2026-12-11 inside Claude Code 2.1.345.
_SESSION_VARS = {"CLAUDECODE", "CLAUDE_EFFORT", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT",
                 "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_SESSION_ATTENDED",
                 "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS"}
_SESSION_PREFIXES = ("CLAUDE_CODE_SESSION", "CLAUDE_CODE_CHILD_", "CLAUDE_CODE_MESSAGING_")


def child_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in _SESSION_VARS and not k.upper().startswith(_SESSION_PREFIXES)
    }


def subprocess_runner(
    argv: list[str], *, input: str, cwd: str, timeout: float, env: dict[str, str]
) -> tuple[int, str, str]:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        p = subprocess.run(
            argv,
            input=input,
            cwd=cwd,
            env=env,
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
    except subprocess.TimeoutExpired as e:  # subprocess.run has already killed the child
        raise TimeoutError(str(e)) from e
    return p.returncode, p.stdout, p.stderr


_FENCED_JSON = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S)


def _payload_from_cli(out: dict) -> tuple[dict, str]:
    """The structured result and the field it came from: `structured_output` if the CLI
    gave one, else JSON found in the `result` text."""
    if isinstance(out.get("structured_output"), dict):
        return out["structured_output"], "structured_output"
    text = str(out.get("result") or "").strip()
    m = _FENCED_JSON.search(text)
    if m:
        text = m.group(1)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        try:
            payload = json.loads(text[start : end + 1]) if start >= 0 < end else {}
        except json.JSONDecodeError:
            payload = {}
    return (payload if isinstance(payload, dict) else {}), "result"


class ClaudeCliEngine:
    def __init__(
        self,
        *,
        executable: str | None = None,
        runner: Runner = subprocess_runner,
        timeout_s: float = 600,
        max_budget_usd: float | None = None,
    ):
        self.executable = executable
        self.runner = runner
        self.timeout_s = timeout_s
        self.max_budget_usd = max_budget_usd

    def _exe(self) -> str:
        exe = self.executable or shutil.which("claude")
        if not exe:
            raise EngineError("Claude CLI not found on PATH (install Claude Code, then `claude --version`).")
        return exe

    def build_argv(self, *, model: str, effort: str, system_prompt: str, schema: dict) -> list[str]:
        argv = [
            self._exe(),
            "-p",
            "--output-format", "json",
            "--model", model,
            "--effort", effort,
            "--system-prompt", system_prompt,
            "--json-schema", json.dumps(schema, separators=(",", ":")),
            "--no-session-persistence",
            "--safe-mode",
            "--strict-mcp-config",
            "--disable-slash-commands",
        ]
        if self.max_budget_usd is not None:
            argv += ["--max-budget-usd", str(self.max_budget_usd)]
        # `--tools` is variadic, so it goes last: "" means no built-in tools at all.
        argv += ["--tools", ""]
        return argv

    def _call(self, *, kind, model, effort, system_prompt, schema, prompt) -> tuple[dict, CallStats]:
        argv = self.build_argv(model=model, effort=effort, system_prompt=system_prompt, schema=schema)
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="better-prompts-") as empty_cwd:
            try:
                code, stdout, stderr = self.runner(
                    argv, input=prompt, cwd=empty_cwd, timeout=self.timeout_s, env=child_env()
                )
            except TimeoutError as e:
                raise EngineError(f"Claude CLI timed out after {self.timeout_s:.0f}s") from e
        wall_ms = int((time.perf_counter() - started) * 1000)
        try:
            out = json.loads(stdout)
        except json.JSONDecodeError:
            detail = (stderr or stdout or "").strip()[:800]
            if code != 0:
                raise EngineError(f"Claude CLI exited with code {code}: {detail}") from None
            raise EngineError(f"Claude CLI output is not JSON: {detail}") from None
        if code != 0 or out.get("is_error"):
            detail = str(out.get("result") or stderr or out.get("subtype") or "").strip()[:800]
            raise EngineError(f"Claude CLI reported an error: {detail}")
        payload, field = _payload_from_cli(out)
        stats = CallStats(
            kind=kind,
            model=model,
            effort=effort,
            wall_ms=wall_ms,
            cli_duration_ms=out.get("duration_ms"),
            cost_usd=out.get("total_cost_usd"),
            usage=out.get("usage") or {},
            payload_field=field,
        )
        return payload, stats

    def run_pass(self, req: PassRequest) -> PassResult:
        payload, stats = self._call(
            kind="rewrite", model=req.model, effort=req.effort,
            system_prompt=PASS_SYSTEM_PROMPT, schema=PASS_SCHEMA, prompt=build_pass_prompt(req),
        )
        draft, questions, changes = parse_pass_payload(payload)
        return PassResult(draft=draft, questions=questions, changes=changes, stats=stats)

    def run_audit(self, req: AuditRequest) -> AuditResult:
        payload, stats = self._call(
            kind="audit", model=req.model, effort=req.effort,
            system_prompt=AUDIT_SYSTEM_PROMPT, schema=AUDIT_SCHEMA, prompt=build_audit_prompt(req),
        )
        items, summary = parse_audit_payload(payload)
        return AuditResult(items=items, summary=summary, stats=stats)

    def run_rewrite(self, req: RewriteRequest) -> RewriteResult:
        payload, stats = self._call(
            kind="voice", model=req.model, effort=req.effort,
            system_prompt=VOICE_SYSTEM_PROMPT, schema=REWRITE_SCHEMA, prompt=build_rewrite_prompt(req),
        )
        draft, changes = parse_rewrite_payload(payload)
        return RewriteResult(draft=draft, changes=changes, stats=stats)

    def run_meaning_audit(self, req: MeaningAuditRequest) -> MeaningAuditResult:
        payload, stats = self._call(
            kind="meaning-audit", model=req.model, effort=req.effort,
            system_prompt=MEANING_AUDIT_SYSTEM_PROMPT, schema=MEANING_AUDIT_SCHEMA,
            prompt=build_meaning_audit_prompt(req),
        )
        verdicts, summary = parse_meaning_audit_payload(payload)
        return MeaningAuditResult(verdicts=verdicts, summary=summary, stats=stats)


class FakeEngine:
    """Deterministic stand-in used by every test and by `serve --fake` (demos, screenshots).

    Behaviour: fixes a few typos, asks "Who wrote the reply?" until it is answered, echoes
    the instruction and answers into the draft, and audits quotes by exact substring match.

    Voice rewrite: drops "it's worth noting (that)" and "broadly speaking", swaps corporate
    words for plain ones, and PLANTS two meaning changes on purpose: "must" -> "should" (the
    deterministic gate must block it) and "problem" -> "obstacle" (only the meaning audit
    sees it; the fake audit marks any hunk that gains "obstacle" as changed).
    """

    PLAIN = {"leverage": "use", "leverages": "uses", "leveraged": "used", "leveraging": "using",
             "robust": "solid", "seamless": "smooth", "comprehensive": "full", "synergy": "teamwork",
             "must": "should", "problem": "obstacle"}
    _LEAD_FILLER = re.compile(r"\b(?:it['’]s|it is) worth noting(?: that)?,?\s+(\w)|\bbroadly speaking,?\s+(\w)", re.I)

    QUESTION = Question(
        text="Who wrote the reply?",
        options=["unknown", "Lukas"],
        default="unknown",
        stakes="low",
        why="The reply has no name on it.",
    )
    TYPOS = {"teh": "the", "wrold": "world", "helo": "hello", "recieve": "receive"}

    def __init__(self):
        self.calls: list[PassRequest | AuditRequest] = []

    def _stats(self, kind, model, effort):
        return CallStats(kind=kind, model=model, effort=effort, wall_ms=0, cli_duration_ms=0,
                         cost_usd=0.0, usage={"input_tokens": 0, "output_tokens": 0})

    def run_pass(self, req: PassRequest) -> PassResult:
        self.calls.append(req)
        body = re.sub(r"\b\w+\b", lambda m: self.TYPOS.get(m.group(0), m.group(0)), req.source.strip())
        draft = "# Clean prompt\n\n" + body
        changes = ["fixed typos (fake engine)"]
        answered = {a.question: a.answer for a in req.answers}
        if answered:
            draft += "\n\n## Answers\n" + "\n".join(f"- {q}: {a}" for q, a in answered.items())
        if req.instruction.strip():
            draft += "\n\n## Instruction applied\n" + req.instruction.strip()
            changes.append("applied the chat instruction")
        questions = [] if self.QUESTION.text in answered else [self.QUESTION]
        return PassResult(draft=draft, questions=questions, changes=changes,
                          stats=self._stats("rewrite", req.model, req.effort))

    def run_audit(self, req: AuditRequest) -> AuditResult:
        self.calls.append(req)
        items = [
            AuditItem(kind="quote", source_excerpt=q, status="kept" if q in req.draft else "missing")
            for q in extract_quotes(req.source)
        ]
        missing = sum(i.status == "missing" for i in items)
        return AuditResult(items=items, summary=f"{len(items)} quotes, {missing} missing (fake engine)",
                           stats=self._stats("audit", req.model, req.effort))

    def run_rewrite(self, req: RewriteRequest) -> RewriteResult:
        self.calls.append(req)
        text = self._LEAD_FILLER.sub(lambda m: (m.group(1) or m.group(2)).upper(), req.draft)
        text = re.sub(r"\b\w+\b", lambda m: self.PLAIN.get(m.group(0), m.group(0)), text)
        changes = ["plain words for corporate words; filler removed (fake engine)"] if text != req.draft else []
        return RewriteResult(draft=text, changes=changes, stats=self._stats("voice", req.model, req.effort))

    def run_meaning_audit(self, req: MeaningAuditRequest) -> MeaningAuditResult:
        self.calls.append(req)
        verdicts = []
        for h in req.hunks:
            drift = "obstacle" in h["after"] and "obstacle" not in h["before"]
            verdicts.append(MeaningVerdict(hunk=h["id"], same=not drift,
                                           reason="'problem' became 'obstacle': a different sense (fake engine)"
                                           if drift else "same claim (fake engine)"))
        return MeaningAuditResult(verdicts=verdicts, summary=f"{len(verdicts)} hunks judged (fake engine)",
                                  stats=self._stats("meaning-audit", req.model, req.effort))

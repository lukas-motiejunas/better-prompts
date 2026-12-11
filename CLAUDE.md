# Better Prompts: rules for workers

A local FastAPI app that rewrites messy multi-author text into a faithful Markdown prompt
through the Claude CLI. Read README.md for what the user sees and STATUS.md for what is
proven. This file is what a worker must not break.

## Map

| File | Role |
|---|---|
| `src/better_prompts/models.py` | Plain dataclasses: the contract between the layers. |
| `prompting.py` | The system prompts, the JSON schemas, the fenced pass/audit prompts, and output parsing. |
| `engine.py` | `Engine` protocol; `ClaudeCliEngine` (real); `FakeEngine` (deterministic; `delay_s` for a slow run). |
| `running.py` | `CallControl` (the PID of a run's CLI child, and its cancel), `RunRegistry` (one run per session), `kill_tree`. |
| `checks.py` | Model-free checks: source quotes and code blocks missing verbatim from the draft. |
| `tells.py` | The style-tell linter: flags only, with line, column and why. Its word lists are the gate's "added filler" vocabulary. |
| `hunks.py` | Splits old draft vs rewrite into sentence-aligned hunks; applies the accepted ones losslessly. |
| `meaning.py` | The deterministic meaning gate: reasons that block a rewritten hunk. |
| `store.py` | SQLite. Append-only tables, enforced by triggers. Settings. Session rename; soft delete as events. |
| `service.py` | One pass: answers, defaults, engine calls, a new revision. Restore. Voice rewrite: propose, apply. |
| `views.py` | Safe Markdown render; word-level diff. |
| `app.py` | FastAPI page + JSON API, with the Host/Origin/JSON guard. |
| `cli.py` | `better-prompts serve`, bound to 127.0.0.1 with no host option. |
| `templates/index.html`, `static/app.{js,css}` | The page: vanilla JS, no build step, nothing from the network. |

## Non-negotiables, and the test that holds each

| Rule | Held by |
|---|---|
| The system prompt demands keeping requirements, quotes and attribution, never inventing, and asking instead of guessing | `tests/test_prompting.py::test_pass_system_prompt_*` |
| Source and previous draft are fenced untrusted data with a random, re-drawn nonce | `test_prompting.py` fence and nonce tests |
| The source is never modified; every revision is kept | SQLite triggers in `store.py`; `test_store.py::test_append_only_*` |
| The app never executes the draft (it only reaches the engine as data) | `test_service.py::test_the_draft_is_only_ever_data_*`; `test_views.py` (no raw HTML) |
| Fast = exactly one CLI call; Deep = rewrite + audit | `test_engine.py::test_one_pass_*`, `test_service.py::test_fast_*`/`test_deep_*` |
| No tools in a pass: print mode, empty temp cwd, `--tools ""`, `--safe-mode`, … | `test_engine.py` argv/cwd tests |
| The source goes through stdin, never argv (Windows 32k limit) | `test_engine.py::test_the_source_goes_through_stdin_*` |
| A pass never inherits an outer Claude Code session's environment | `test_engine.py::test_the_child_does_not_inherit_*` |
| The question flow works inside the page | `tests/test_browser.py` (headless Edge) |
| Binds to 127.0.0.1:8770 only; foreign Host/Origin refused; writes must be JSON | `test_cli.py`, `test_app.py` |
| The voice rewrite is opt-in: a pass never rewrites; a proposal is not a revision | `test_rewrite_service.py::test_a_pass_never_rewrites_on_its_own`, `::test_a_fast_proposal_*` |
| Every rewritten hunk runs the meaning gate; a blocked hunk can never be applied | `test_meaning.py` (each check pinned by a failure the study recorded), `test_rewrite_service.py::test_a_blocked_hunk_is_refused_even_if_sent` |
| Only accepted hunks reach the new revision; any accept/reject mix rejoins losslessly | `test_hunks.py`, `test_rewrite_service.py::test_only_accepted_hunks_*` |
| No prompt or page text aims at AI or plagiarism detectors | `test_prompting_voice.py::test_no_prompt_or_page_text_aims_at_detectors` |
| Cancel and timeout kill the run's own CLI PID and its children, never by name; no orphan | `test_running.py` (real Python process trees) |
| A cancelled pass or rewrite keeps no revision or proposal, and is recorded | `test_cancel_service.py`, `test_app.py::test_cancel_*` |
| One run per session at a time (so a cancel cannot hit the wrong run) | `test_running.py::test_the_registry_*`, `test_app.py::test_cancel_a_running_pass_through_the_api` |
| Deleting a session is soft, needs `{"confirm": true}`, and is restorable for 7 days | `test_store.py::test_a_deleted_session_is_restorable_for_7_days`, `test_app.py::test_delete_needs_confirm_*` |

If you change one of these, change its test in the same commit, and say why in the body.

## Rules

- **Tests never call the real CLI.** Use `FakeEngine`, or `ClaudeCliEngine(runner=...)`
  with a fake runner (it receives `control=`; accept it). Engine stubs take `(req, control=None)`. `tests/conftest.py` makes spawning `claude` raise. Do not weaken it.
- **Every CLI flag must exist.** `tests/fixtures/claude_help.txt` is `claude --help`
  2.1.345. A test fails if the engine passes a flag not listed there. After a CLI upgrade,
  re-record it (`claude --help`, keeping the header line) and re-run the tests. Never
  invent flags; `--bare` is not usable (it needs an API key, not OAuth).
- **Model output is untrusted.** In JS, write it with `textContent`. Use `innerHTML` only
  for HTML the server escaped (`render_markdown` with raw HTML off, `diff_html`).
- **Append-only stays append-only.** Do not add UPDATE or DELETE paths for sources,
  revisions, questions, calls, rewrites, rewrite_applications, cancellations or
  session_events. Deleting a session is an event, not a DELETE; nothing purges it yet. Restore means copying
  into a new revision. Schema changes are new tables (no ALTER): owners have databases.
- **A meaning-gate change needs a fixture from a real failure** (the study's or a recorded
  real run) and a passing twin. If the gate wrongly blocks or passes twice, add a check;
  do not tune the voice prompt instead.
- **Settings reach the CLI as argv.** A model name must not start with `-`; an effort must
  be one the CLI lists. Validation lives in `store.update_settings`.
- **No frontend framework, no CDN, no build step.** Plain HTML/CSS/JS. Light and dark via
  `prefers-color-scheme`, one indigo accent (not amber or brown).
- **Windows first.** No shell scripts in the product; paths via `pathlib`.
- **TDD.** Test first and watch it fail for the right reason. An import error is not a
  red for each assertion; when the red was only a missing module, prove the test bites by
  breaking the code on purpose (STATUS.md lists the mutants already checked).

## Git and scrub

- The identity is repo-local (Lukas). Do not change it. Commits carry **no** Co-Authored-By
  trailers (the commit-msg hook strips them anyway).
- Run `scrub check` before each commit; it must exit 0. Never `--no-verify`; never edit or
  disable the hooks. If a hook refuses, fix the cause.
- Never commit `.claude/settings.local.json`, `.superpowers/`, `.remember/`, `data/` or
  `.e2e/`. Small commits, with the why in the body. Never push; set no remote; no `git stash`.

## The real end-to-end check (costs money; about 3 CLI calls)

1. `uv run better-prompts serve --db .e2e\real.sqlite3`. Keep the owner's `data\` out of it.
   If 8770 is taken (`Get-NetTCPConnection -LocalPort 8770`; a WSL relay held it once), pass
   `--port 8771`; never stop a process you did not start.
2. POST a pass in `fast` mode with `docs/e2e-sample.txt`, answer its questions, then POST
   one in `deep` mode (the same JSON the page sends; see `tests/test_app.py::_run`).
3. Screenshot with headless Edge using a fresh `--user-data-dir` (or Playwright with
   `channel="msedge"`, whose viewport is exact: 420 measured, no iframe needed). The PNG can appear after
   msedge returns, so poll for it. Measured quirks: Edge clamps the viewport to ≥492 px,
   so shoot 420 px through a 420-px `<iframe>` wrapper page. Use `--virtual-time-budget`
   of ~15000, or the second chained fetch is not painted.
4. Record times and costs in STATUS.md; stop the server by its exact PID.

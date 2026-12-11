# Status

Last updated **2026-12-11**. Claude CLI **2.1.345**, Windows 10, Python 3.13.7, uv 0.13.13.
"Proven" means measured or run, not reasoned about.

## Proven with the real CLI (2026-12-11)

One real Fast pass and one real Deep audit pass ran through the running app
(`uv run better-prompts serve --db .e2e\real.sqlite3`, HTTP API, port 8770). The source
was `docs/e2e-sample.txt`: 860 characters I wrote, with a duplicated Lukas quote, an
unsigned reply, a "somebody (?)" request, a code block and Lithuanian letters.
Guidance: *Regroup*, *Keep quotes exact*, *Keep who-said-what*.

| Pass | CLI call | Model / effort | Wall time | CLI `duration_ms` | Cost (API-equivalent) | Tokens (cache-write in / out) |
|---|---|---|---|---|---|---|
| Fast (r1) | rewrite | haiku / low | 12.9 s | 10.6 s | $0.0016 | 2,476 / 2,260 |
| Deep (r2) | rewrite | opus / high | 24.3 s | 22.1 s | $0.0761 | 3,193 / 2,528 |
| Deep (r2) | audit | opus / high | 28.3 s | 27.3 s | $0.0938 | 2,795 / 3,570 |

- Fast end to end (HTTP): **12.97 s, $0.0016**. Deep end to end: **52.68 s, $0.1699**.
- A fourth, tiny Fast call (55 characters) went straight through `ClaudeCliEngine`: 5.2 s
  wall, $0.00045. It confirmed that the CLI fills `structured_output` even with `--tools ""`
  (`payload_field = structured_output`, exit 0; see commit 05ba77a).
- **Total real spend: $0.172 API-equivalent across 4 CLI calls.**
- Caveat: one sample per mode on one short text. The ~2.3 s gap between wall time and CLI
  `duration_ms` is process start-up. Expect spread; these are not averages.

What the real passes showed:
- Fast asked 3 questions: who wrote the unsigned reply (high stakes), what "that" and
  "the 15th" refer to (high), and who wanted dark mode (low). It merged the duplicated
  quote and kept the ffmpeg line verbatim. But it turned Lukas's *opinion* ("under 90
  seconds") into a hard requirement, which is a meaning change.
- Deep (with the Fast questions answered) moved that back to "Lukas's position" and said
  so in its changes. Its audit listed 19 items (18 kept, 1 changed, 0 missing) and flagged a
  remaining interpretive framing: "don't change the ffmpeg line" filed under "Hard
  Requirements".
- No local "not found verbatim" findings on either draft. UTF-8 (Rūta) survived stdin
  and stdout. The typo inside a quote stayed verbatim while the typos outside were fixed.

Screenshots (headless Edge, looked at; the fixes they prompted are in commit fb3ebbe):
- `docs/screenshots/real-1280.png`: the page at 1280×900 after the Deep pass (dark: headless Edge follows the OS).
- `docs/screenshots/real-1280-diff.png`, `real-1280-audit.png`: the Diff and Audit tabs.
- `docs/screenshots/real-1280-light.png`: light scheme (`--blink-settings=preferredColorScheme=1`).
- `docs/screenshots/real-420.png`: a true 420-px layout. Headless Edge clamps its viewport to
  492 px (measured: `innerWidth=492` with `--window-size=420`), so the 420 shot renders the
  app inside a 420-px iframe.
- `docs/screenshots/real-questions-r1.png`: the real Fast questions (Playwright element shot).

The server was confirmed listening on `127.0.0.1:8770` only (`Get-NetTCPConnection`) and
was stopped by its PID.

## Proven by tests (FakeEngine or fake runner; `uv run pytest -q` → 103 passed)

- The prompt contract: faithfulness rules, ask-instead-of-guessing, the fenced source and
  draft, nonce re-draw on collision, the nonce differing across prompts.
- The CLI argv: print mode, JSON schema, model/effort, `--tools ""`, `--safe-mode`,
  `--strict-mcp-config`, `--disable-slash-commands`, `--no-session-persistence`, the
  optional `--max-budget-usd`. **Every flag is checked against the recorded `claude --help`.**
- The source goes through stdin (a 60k source keeps argv under 32k); each call runs in an
  empty temp cwd that is then removed; the outer Claude Code session variables are dropped
  from the child environment while auth variables stay.
- CLI errors, non-JSON output, a missing draft, timeouts and a missing executable become
  clear `EngineError`s (HTTP 502 with the message in the UI).
- Append-only storage: UPDATE and DELETE abort on sources, revisions, questions and calls.
- The loop: answers stored and fed; low-stakes defaults applied; high-stakes never guessed;
  answers carry across passes; stale answers refused; source edits make new source rows;
  restore copies into a new revision with no CLI call; the draft only ever reaches the engine as data.
- The diff: word-level, escaped, line breaks ignored; 60k adversarial characters in ~1 s.
- Markdown preview: raw HTML and `javascript:` links are not passed through.
- HTTP: the full loop via the API; export is byte-identical with a `.md` attachment; a
  60k source round-trips; foreign Host → 403, foreign Origin → 403, non-JSON write → 415.
- **Browser** (`tests/test_browser.py`, headless Edge via Playwright): paste → guide →
  Send → the default pre-selected → click another answer → re-pass → Diff/Raw → view r1 →
  restore → export download (identical to Raw) → Deep audit table → `#diff`/`#audit` hash
  tabs, with zero console errors or failed requests.

Tests checked to bite (deliberate mutants, each restored afterwards): JS answer wiring
removed → browser test fails; triggers removed → 4 store tests fail; the source moved to
argv → 1 engine test fails; "Ask instead of guessing" removed → 1 prompting test fails;
high-stakes defaults guessed → 1 service test fails; a constant nonce → **survived
at first**, and two tests were added that now fail on it.

## Fakes only (works with FakeEngine; never run against the real CLI)

- A **50k+ character source through the real CLI** (cost and time). Proven only up to the
  engine boundary: stdin, the argv size, storage, the API and diff speed.
- A real Fast pass driven by clicking in the page. The real passes went through the same
  HTTP endpoints the page uses, and the page behaviour is proven by the browser test on FakeEngine.
- Restore, export and the chat instruction with real model output (they do not depend on the engine).
- `--max-budget-usd` being hit, and the timeout kill, with the real CLI.

## Not built / known gaps

- Revision-to-revision diff (the Diff is always source → revision).
- Heading anchors in the preview: a draft's in-page link like `#thumbnail-export` goes nowhere.
- Cancelling a running pass (only the `--timeout` kill exists); streaming progress (a
  seconds counter is shown instead).
- Renaming or deleting sessions (sessions are titled by their first source line).
- The cost of a failed CLI call is not recorded (no revision is created).
- Unsent source text kept in the browser's localStorage is implemented but not tested.
- No automated light/dark contrast check; both schemes were checked by eye in screenshots.

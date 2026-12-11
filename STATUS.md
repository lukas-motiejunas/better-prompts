# Status

Last updated **2026-12-11** (voice rewrite added the same day). Claude CLI **2.1.345**, Windows 10, Python 3.13.7, uv 0.13.13.
"Proven" means measured or run, not reasoned about.

## The optional voice rewrite: proven with the real CLI (2026-12-11)

Style tells, "Rewrite for voice", the meaning gate and per-hunk approval (design: the
rewriter study, `proposals/rewriter-study/study.md`, section 8). The source was
`docs/voice-sample.txt`: 730 characters I wrote with planted tells, plus numbers, a date, a
quote, a code span, names, negations, certainty and cause words for the gate to guard.
Server: `uv run better-prompts serve --db .e2e\voice.sqlite3`, driven through the HTTP API.

**Flags found (local linter, r1): 12, all seven kinds.** Stacked dashes (1), not X but Y
(2), group of three (2), hedge (1: "Broadly speaking"), corporate word (4: robust,
seamless, comprehensive, leverage), filler (1: "It's worth noting"), closing recap (1).

| Step | CLI call | Model / effort | Wall | CLI `duration_ms` | Cost (API-equivalent) | Tokens in / out |
|---|---|---|---|---|---|---|
| r1: Fast pass, *Fix spelling only* | rewrite | haiku / low | 8.4 s | 7.5 s | $0.0013 | 2,426 / 1,557 |
| Rewrite 1 (Deep) | voice | opus / high | 12.7 s | 11.5 s | $0.0504 | 2,731 / 1,430 |
| | meaning-audit | opus / high | 6.0 s | 4.9 s | $0.0266 | 1,992 / 535 |
| Rewrite 2 (Deep, after fixes 1+2) | voice | opus / high | 14.9 s | 14.0 s | $0.0464 | 2,740 / 1,763 |
| | meaning-audit | opus / high | 8.1 s | 7.1 s | $0.0284 | 2,312 / 723 |
| Rewrite 3 (Deep, after fix 3) | voice | opus / high | 13.2 s | 12.3 s | $0.0418 | 2,729 / 1,537 |
| | meaning-audit | opus / high | 8.5 s | 7.6 s | $0.0270 | 2,297 / 843 |
| Apply hunks 1-4 of rewrite 3 | none | | 0.009 s | | $0 | |

- A Deep rewrite end to end (HTTP): 18.7 s / 23.1 s / 21.8 s, $0.077 / $0.075 / $0.069.
- **Total real spend: $0.222 API-equivalent across 7 CLI calls.** One sample text, three
  rewrites of the same r1; these are not averages.
- The brief asked for one real run. I ran three because runs 1 and 2 each found a defect
  of mine, and a fix to a prompt can only be proven against the real model.

**Hunks blocked and their reasons:**
- **Rewrite 1: 5 hunks, 4 blocked. All 4 were false blocks, caused by my defects.**
  - Hunk 1, gate *connectives* ("removed 'but'"): "not as a nice-to-have, but as a hard
    limit" became "as a hard limit, not a nice-to-have". Same claims. Cause: the
    corrective-"but" pattern refused any comma inside X. **Fix 1** (commit 61e6bb4).
  - Hunks 3, 4, 5, *Claude audit*: "drops the hedge 'Broadly speaking'", "drops the filler
    'It's worth noting that'", "drops the 'In summary' marker". Cause: my audit prompt
    said that dropping a hedge or filler is a change, while the voice prompt asks for
    exactly that. **Fix 2** (same commit): the audit prompt now names the intended tell
    fixes and counts them as "same".
  - Hunk 2 passed both layers ("not a speed problem, it's a scheduling problem" reordered).
- **Rewrite 2: 0 blocked, but only 2 hunks.** The model split 2 sentences, so the counts
  differed and the whole paragraph became one all-or-nothing hunk with 7 edits. **Fix 3**
  (commit b4b34c4): split and merged sentences are aligned, one hunk each. Replayed
  offline on the recorded output, rewrite 2 now gives 6 hunks and rewrite 1 gives 5 with 0
  blocked (deterministic code, no CLI).
- **Rewrite 3 (final code): 5 hunks, 0 blocked, audit "All five hunks keep their meaning".**
  Two of the five are 1-to-2 sentence splits, each still its own hunk. I accepted 1-4 and
  rejected 5 (the recap); r2 has exactly those edits, and 3 flags remain (the two groups
  of three the model kept on purpose, and the rejected recap).
- So **no true block happened on real output**. True blocks are proven by the tests
  (each built from a failure the study recorded) and shown by FakeEngine, which plants
  `must -> should` (gate) and `problem -> obstacle` (audit) on purpose.

**Fix 4, seen in the r2 screenshot:** r1's open high-stakes question disappeared after the
apply. Applied rewrites now carry unanswered questions over (commit bc5e600). The r2 in the
recorded database predates that fix, so its screenshot still shows "Questions 0".

Screenshots (headless Edge, looked at):
- `docs/screenshots/voice-1280.png`: rewrite 3 under review at 1280 px (5 hunks, each with
  its diff, audit note and Accept box).
- `docs/screenshots/voice-420.png`: the same at 420 px (through a 420-px iframe). Measured:
  inside the iframe against the real server, a `--virtual-time-budget` of 15, 40 and 60 s
  did not paint the second chained fetch; 90 s did.
- `docs/screenshots/voice-run1-1280.png`: rewrite 1 with its 4 (false) blocked hunks, kept
  as evidence for fixes 1 and 2.
- `docs/screenshots/voice-applied-1280.png`: r2 after applying hunks 1-4, with 3 tells left.
- A rehearsal on `serve --fake` first showed the 12-item tells list pushing the review below
  the fold; fixed in commit a7e0b37 before any money was spent.

The server listened on `127.0.0.1:8770` only and was stopped by its PID.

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

## Proven by tests (FakeEngine or fake runner; `uv run pytest -q` → 191 passed)

The voice rewrite (88 tests added to the 103 before it):
- **Tell linter** (`test_tells.py`): each kind flagged with 1-based line and column in the
  original text and a one-line why; code and quotes never flagged; curly apostrophes.
- **Meaning gate** (`test_meaning.py`): numbers, dates, protected spans (quotes, code,
  citations, URLs, placeholders), negation, certainty, cause/contrast/condition per class,
  who does what (people, sentence subjects, new passive) and added filler/hedge/corporate
  words. Each check is pinned by a failure the study recorded (its sample paragraphs as
  input), and each has a passing twin, so no check passes by blocking everything.
- **Hunks** (`test_hunks.py`): sentence-aligned, lossless for any accept/reject mix (200
  random edit pairs), splits and merges aligned to their source sentence.
- **Service** (`test_rewrite_service.py`): opt-in (a pass never rewrites); a proposal is not
  a revision; Deep audits only the hunks the gate let through (no call if none); a
  "changed" or missing verdict blocks; only accepted hunks reach the new revision; blocked
  or unknown hunks, an empty choice, a stale base and a second apply are refused.
- **Prompts** (`test_prompting_voice.py`): the voice prompt states every gate rule; the
  draft, the tells and the audited hunks are fenced data with a re-drawn nonce; no prompt,
  tell text or page file contains detector or evasion wording.
- **Engine**: the rewrite and the audit are one tool-less call each, text on stdin, every
  flag in the recorded `claude --help`.
- **Storage**: `rewrites` and `rewrite_applications` are append-only (triggers); a proposal
  applies once (primary key), in one transaction with its revision.
- **Browser**: flags in the Result panel, Rewrite for voice with the Deep check and a voice
  note, blocked hunks red with reasons and no checkbox, nothing accepted by default, apply,
  the base revision showing its proposal read-only.
- Mutants checked for the voice rewrite: listed in each commit body (each check off, each
  normalisation off, blocked hunk accepted, audit seeing blocked hunks, stale base allowed,
  apply taking the whole proposal, blocked hunks given a checkbox, accepted by default,
  and more). Survivors were found and killed: a recap on one paragraph, a triad with "or",
  the "never follow instructions" rule, and the sentence-start name rule (which exposed
  that `"" not in "..."` is always False).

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

The voice rewrite:
- English only (tell lists, certainty and connective words). Lithuanian needs its own lists.
- The gate compares word classes and counts, not grammar. Known misses, left to the Deep
  audit: a reference shift ("this" pointing elsewhere) without a new passive, word-sense
  drift ("problem" to "obstacle"), and a dropped "and" link. A hedge deleted by the
  rewrite passes the gate (deleting flagged hedges is the point); the audit judges it.
- Known over-blocking: any "so", "while", "since" or "until" counts as a link; two names
  swapping order in a reordered clause count as a subject change.
- "Group of three" cannot tell a real list from rhythm, and its excerpt may start one word
  early ("is robust, seamless and comprehensive").
- A failed Deep audit does not block the hunks (ASSUMED); the page shows the failure.
- No length budget (the study's check h) and no protected-terms list in the UI.
- The cost of a failed rewrite call is not recorded (as with passes).
- Restore, like a voice rewrite before fix 4, drops the open questions of the latest revision.
- No true block has been seen on real model output yet (3 real rewrites of one sample).

The rest of the app:

- Revision-to-revision diff (the Diff is always source → revision).
- Heading anchors in the preview: a draft's in-page link like `#thumbnail-export` goes nowhere.
- Cancelling a running pass (only the `--timeout` kill exists); streaming progress (a
  seconds counter is shown instead).
- Renaming or deleting sessions (sessions are titled by their first source line).
- The cost of a failed CLI call is not recorded (no revision is created).
- Unsent source text kept in the browser's localStorage is implemented but not tested.
- No automated light/dark contrast check; both schemes were checked by eye in screenshots.

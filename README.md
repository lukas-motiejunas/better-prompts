# Better Prompts

A local app that turns long, messy, multi-author text (notes, quotes, code blocks,
who-said-what) into one clean, **faithful** Markdown prompt. The rewriting is done by
the Claude CLI on your machine. The app keeps every source and every revision, asks
instead of guessing, and shows you what changed.

![The app at 1280 px after a Deep audit pass](docs/screenshots/real-1280.png)

**Status:** a working local app, built and tested on Windows 10 with Claude CLI 2.1.345. What
is proven (measured or run, with dates) and what is not is in [STATUS.md](STATUS.md).
Licence: MIT.

## Setup (Windows first)

You need:

1. **uv**, the Python tool. In PowerShell: `winget install astral-sh.uv`, then open a new
   terminal. uv fetches Python 3.12+ itself if needed.
2. **Claude Code**, signed in. `claude --version` must work in a terminal. Run `claude` once
   to sign in if you have not yet. The app calls `claude -p` for every pass.

Then get the code and start it:

```powershell
git clone https://github.com/lukas-motiejunas/better-prompts.git
cd better-prompts
uv sync
uv run better-prompts serve
```

Open <http://127.0.0.1:8770/>. Stop the server with `Ctrl+C`.

`serve` options:

| Option | What it does |
|---|---|
| `--port 8770` | Port. The host is always `127.0.0.1` (there is no option to expose it). |
| `--db data\better-prompts.sqlite3` | Where sessions, sources and revisions are stored (default: `data\` under the folder you start from). |
| `--fake` | Use the built-in fake engine: no CLI calls and no cost. For trying the UI. |
| `--max-budget-usd 0.50` | Passes `--max-budget-usd` to every CLI call, a per-call spending cap. |
| `--timeout 600` | Seconds before a CLI call is killed (with any processes it started). |

## The page

```
┌ Better Prompts [Session ▾] ────── [Fast ▾] [Deep audit] ┐
│ SOURCE      │ GUIDANCE + QUESTIONS │ RESULT [Rendered|Raw|Diff|Audit|Rewrite] │
│             │                      │ Style tells · [Rewrite for voice]        │
├─────────────┴──────────────────────┴──────────────────────────────────┤
│ > instruction for the next pass…  [Send] [Cancel] │  [Copy .md] [Export .md] │
└──────────────────────────────────────────────────────────────────────┘
```

**Top bar**
- **Session picker / New**: each session has its own sources and revisions. *New* starts
  an empty one; old sessions stay in the picker.
- **Session ▾**: rename the session (leave the name empty to name it by its first source
  line), or delete it. *Delete this session…* asks first. A deleted session leaves the
  picker and can be restored from *Recently deleted* in the same menu **for 7 days**.
  After that it can no longer be restored, but it is not erased from the database file:
  the app never deletes sources or revisions.
- **Fast ▾**: settings, namely the model and effort for Fast and for Deep. Defaults: Fast =
  `haiku` + `low`; Deep = `opus` + `high`.
- **Deep audit**: runs a Deep pass (see below).

**Source**: paste or type the text, 50k+ characters is fine. *Monospace* switches the
font. The source is never overwritten: each pass stores the text it used, and an edited
source is stored as a new copy. Unsent edits survive a page reload (browser storage).

**Guidance**: what the pass may do.
- *Fix spelling only*: typos and grammar; keep order and wording.
- *Regroup, keep content*: reorder into clear sections, keeping everything. This and
  *Fix spelling only* exclude each other.
- *Adapt for Claude Code*: shape the result as a Claude Code task (context, goal,
  constraints, acceptance criteria) without adding requirements.
- *Keep quotes exact*: quotes stay character-for-character, typos included. Unchecked,
  the model may fix typos inside quotes, but must list each edit.
- *Keep who-said-what*: label contributions by name. Unchecked, labels may go where the
  text reads as one voice, but nothing may be attributed to the wrong person.
- *Anything else*: free text for the model.

Whatever you tick, the app always tells the model to keep every requirement, quote and
attribution, never to invent, and to **ask instead of guessing**.

**Questions**: ambiguities that would change the result, each with options. A
low-stakes question has its default pre-selected; a high-stakes one is marked *needs your
answer* and is never guessed. Pick an option (or type *Other*), and your answers go into the
next pass. Answers are remembered for the whole session.

**Not found verbatim**: a free, model-free check on every pass. It lists any quote or code
block from the source that the draft does not contain word-for-word.

**What this pass did**: the model's own list of changes.

**Result**
- *Rendered*: the Markdown preview (raw HTML in a draft is shown as text, never run).
- *Raw*: the Markdown, selectable.
- *Diff*: source → this revision, word by word. Struck-through text was removed and
  highlighted text was added. Check every removal. *Compare with* picks what to compare
  against: the source (default) or any other revision of the session.
- *Audit*: appears after a Deep pass (see below).
- *Rewrite*: appears after a *Rewrite for voice* (see below).
- *Revision*: every pass is a revision (r1, r2, …). Pick one to view it. *Restore* copies
  an older draft into a new revision and continues from there; nothing is deleted.
- The line under it shows each CLI call's time, tokens and cost. Cost is
  **API-equivalent**, read from the CLI's JSON: what those tokens would cost on the API,
  not a bill.

**Chat bar**: type what to change ("you missed the part about the video", "move that up",
"keep these words") and press **Send** (or `Ctrl+Enter` in the source). Empty Send just
runs a pass. While a pass or a voice rewrite runs, **Cancel** appears next to Send: it stops
that CLI process (by its process ID, with its children), keeps nothing from the run, and
notes the cancel under the revision bar. One run per session at a time. **Copy .md** copies the shown revision; **Export .md** downloads it.

A URL hash opens a tab directly: `http://127.0.0.1:8770/#diff`, `#raw`, `#audit`, `#rewrite`.

## Style tells and Rewrite for voice (optional)

**Style tells** is a list in the Result panel. It flags writing tells in the shown revision,
each with its line, column and a one-line reason: stacked dashes, "not X but Y", groups of
three, filler ("it's worth noting"), hedges ("broadly speaking", "on the whole"), corporate
words (leverage, robust, seamless, synergy, comprehensive) and a closing recap. It is
computed on your machine, costs nothing and **changes nothing**. Code and quotes are never
flagged: they are someone's exact words.

**Rewrite for voice** runs only when you press it, on the latest revision. One CLI call asks
Claude for a clearer version in your voice that fixes the flagged tells and keeps the meaning.
Add a *voice note* if you like ("first person, British spelling"). Tick *Deep check* to add a
second call in which Claude judges every change for meaning.

The answer is **not** applied. The *Rewrite* tab splits it into hunks (a sentence, or a few
sentences that were split or merged), each with its diff. Every hunk runs through a
**meaning check** first. A hunk is **blocked** (red, with the reason, no Accept box) if it
changes:

- a number, amount or date;
- a quote, code, citation, link or placeholder (`{name}`, `[TODO]`);
- a negation (not, no, never, without);
- how sure or binding a claim is (must, may, should, always, will, suggests, shows);
- a cause, contrast or condition link (because, so, but, although, while, if, unless);
- who does what (the people named, who leads each sentence, or a new passive that hides who acts);
- or if it **adds** filler, a hedge or a corporate word.

With *Deep check*, a hunk is also blocked when Claude's judge says its meaning changed.

Tick **Accept** on the hunks you want (nothing is accepted until you tick it), then press
**Apply accepted**. Only those hunks go into a new revision (labelled *voice*); rejected and
blocked hunks keep the old text. Open questions stay open. The proposal stays visible on the
revision it rewrote. Measured on one 730-character sample (2026-12-11, three Deep runs with
`opus`/`high`): 18.7 to 23.1 s and $0.069 to $0.077 API-equivalent each; applying makes no CLI call.

This is a clarity and voice tool. It is **not** aimed at AI or plagiarism detectors: it
shows no detector score and makes no claim about how text will be scored.

## Fast vs Deep

| | Fast (Send) | Deep audit |
|---|---|---|
| Model / effort (defaults) | `haiku` / `low` | `opus` / `high` |
| CLI calls | 1 | 2: the rewrite, then a faithfulness check |
| Measured on an 860-char sample (2026-12-11) | 12.9 s, $0.0016 | 52.7 s, $0.170 |
| Use it for | everyday cleanup and iterations | before you rely on the result |

The **faithfulness check** is a second call that compares the new draft with the source. It
lists every requirement, quote and attribution in the source and marks each **kept**,
**changed** or **missing** (invented content is reported as *changed*, note *invented*).
In the measured sample, Fast turned one person's opinion into a hard requirement; the
Deep pass fixed that and its audit flagged a remaining interpretive change.

## How a pass is run (and why it is safe)

Each pass is one `claude -p` call, made from a fresh, empty temp folder, with:
`--output-format json --json-schema … --system-prompt … --model … --effort …`
`--tools ""` (no tools at all), `--safe-mode` (none of your CLAUDE.md, hooks, plugins, skills or
MCP servers), `--strict-mcp-config`, `--disable-slash-commands` and `--no-session-persistence`.
The text goes through stdin (Windows limits a command line to 32,767 characters). The
source and the previous draft are fenced as untrusted data, so pasted text cannot pose
as instructions. The app never runs the resulting prompt; it only shows it.

The server listens on `127.0.0.1` only, and refuses requests whose Host or Origin is
not this machine's own page. The database (`data\` by default) holds your prompts and is
gitignored.

## Development

```powershell
uv run pytest -q                    # everything, including the browser test
uv run pytest -q -m "not browser"   # without the headless-Edge test
```

Tests never call the real CLI (a guard in `tests/conftest.py` fails any attempt). The
browser test drives the installed Microsoft Edge headless through Playwright. See
`CLAUDE.md` for the project rules and `STATUS.md` for what is proven.

Some docs mention `proposals/rewriter-study/`: that study lives outside this repository and is
not published.

## Licence

MIT. See [LICENSE](LICENSE). The dependencies (FastAPI, Uvicorn, Jinja2, markdown-it-py; for
the tests pytest, Playwright and httpx2) keep their own licences. The app calls the Claude CLI
you install and sign in to yourself; it is not part of this repository.

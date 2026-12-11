"""The whole loop through the real page in headless Edge (FakeEngine, no CLI, no cost).

Proves what the API tests cannot: that the page's JS turns clicks into the right requests:
the question flow works inside the app (default pre-selected, answer picked by clicking,
fed to the next pass), and Diff, Raw, revisions, restore, export and Deep audit work.

Uses the installed Microsoft Edge through Playwright's `channel="msedge"` (nothing is
downloaded), always headless. Skipped when Edge or Playwright is missing.
"""

import socket
import threading
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
pytestmark = [pytest.mark.browser, pytest.mark.skipif(not EDGE.exists(), reason="needs Microsoft Edge")]

SOURCE = 'teh reply from somebody. Lukas said "ship it"'


@pytest.fixture
def server(tmp_path):
    import uvicorn

    from better_prompts.app import create_app
    from better_prompts.engine import FakeEngine
    from better_prompts.store import Store

    fake = FakeEngine()
    app = create_app(store=Store(tmp_path / "bp.sqlite3"), engine=fake)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not srv.started and time.time() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", fake
    srv.should_exit = True
    thread.join(5)


def test_the_whole_loop_in_a_real_browser(server, tmp_path):
    url, fake = server
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900}, accept_downloads=True)
        errors = []
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: r.status >= 400 and errors.append(f"{r.status} {r.url}"))
        page.goto(url + "/")

        # 1. paste + guide + pass
        page.fill("#source", SOURCE)
        page.check('input[name="regroup"]')
        expect(page.locator('input[name="spelling_only"]')).not_to_be_checked()  # mutually exclusive
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(1)
        expect(page.locator("#rendered h1")).to_have_text("Clean prompt")
        assert fake.calls[0].guidance.regroup is True

        # 2. the question, with its low-stakes default pre-selected, answered in the page
        q = page.locator("#questions fieldset.q")
        expect(q.locator("legend")).to_contain_text("Who wrote the reply?")
        expect(q.locator('input[value="unknown"]')).to_be_checked()
        q.locator('input[value="Lukas"]').check()
        page.fill("#chat", "move it up")
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(2)
        expect(page.locator("#rendered")).to_contain_text("Who wrote the reply?: Lukas")
        expect(page.locator("#rendered")).to_contain_text("move it up")
        expect(page.locator("#q-count")).to_have_text("0")
        assert [(a.question, a.answer) for a in fake.calls[-1].answers] == [("Who wrote the reply?", "Lukas")]
        expect(page.locator("#chat")).to_have_value("")

        # 3. preview modes
        page.click('[data-tab="diff"]')
        expect(page.locator("#diff ins").first).to_be_visible()
        expect(page.locator("#diff del").first).to_contain_text("teh")
        page.click('[data-tab="raw"]')
        expect(page.locator("#raw")).to_contain_text("# Clean prompt")

        # 4. revisions: view r1, restore it as r3
        page.locator("#revisions").select_option(label="r1 · fast")
        expect(page.locator("#raw")).not_to_contain_text("move it up")
        page.click("#restore")
        expect(page.locator("#revisions option")).to_have_count(3)
        expect(page.locator("#restore")).to_be_hidden()  # r3 is the latest

        # 5. export downloads exactly the shown draft
        with page.expect_download() as dl:
            page.click("#export")
        exported = Path(dl.value.path()).read_text(encoding="utf-8")
        assert exported == page.locator("#raw").inner_text()
        assert dl.value.suggested_filename.endswith("-r3.md")

        # 6. Deep audit adds the faithfulness table
        page.click("#deep")
        expect(page.locator("#revisions option")).to_have_count(4)
        page.click('[data-tab="audit"]')
        expect(page.locator("#audit .status").first).to_have_text("kept")
        expect(page.locator("#audit")).to_contain_text('"ship it"')

        # the source pane still holds the original text
        expect(page.locator("#source")).to_have_value(SOURCE)

        # a URL hash opens that tab (bookmarkable views, screenshots without clicks)
        page.goto(url + "/#diff")
        expect(page.locator('[data-tab="diff"]')).to_have_attribute("aria-selected", "true")
        expect(page.locator("#diff ins").first).to_be_visible()
        page.goto(url + "/#audit")
        expect(page.locator('[data-tab="audit"]')).to_have_attribute("aria-selected", "true")
        expect(page.locator("#audit .status").first).to_be_visible()
        browser.close()
    assert errors == []


VOICE_SOURCE = "It's worth noting that we leverage the cache. You must fix it. The problem is the cache."


def test_tell_flags_and_the_voice_rewrite_with_per_hunk_approval(server):
    """Flags shown in the Result panel; Rewrite for voice (Deep) proposes 3 hunks: one fine,
    one blocked by the gate (must -> should), one blocked by the audit (problem -> obstacle).
    Only the accepted hunk lands in the new revision."""
    from better_prompts.models import MeaningAuditRequest, RewriteRequest

    url, fake = server
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: r.status >= 400 and errors.append(f"{r.status} {r.url}"))
        page.goto(url + "/")
        page.fill("#source", VOICE_SOURCE)
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(1)

        # the flags: location, label, why; nothing has been rewritten
        tells = page.locator("#tells li")
        expect(tells.filter(has_text="Corporate word")).to_have_count(1)
        expect(tells.filter(has_text="Corporate word")).to_contain_text("line 3, col")
        expect(tells.filter(has_text="Corporate word")).to_contain_text("leverage")
        expect(page.locator('[data-tab="rewrite"]')).to_be_hidden()
        assert not any(isinstance(c, RewriteRequest) for c in fake.calls)

        # opt-in: Rewrite for voice with the Deep check
        page.check("#rewrite-deep")
        page.fill("#voice-note", "first person")
        page.click("#rewrite")
        expect(page.locator('[data-tab="rewrite"]')).to_have_attribute("aria-selected", "true")
        expect(page.locator("#rewrite-pane .hunk")).to_have_count(3)
        blocked = page.locator("#rewrite-pane .hunk.blocked")
        expect(blocked).to_have_count(2)
        expect(blocked.nth(0)).to_contain_text("certainty")
        expect(blocked.nth(1)).to_contain_text("Claude audit")
        expect(blocked.locator("input[type=checkbox]")).to_have_count(0)  # a blocked hunk cannot be accepted
        assert isinstance(fake.calls[-1], MeaningAuditRequest)
        assert [c for c in fake.calls if isinstance(c, RewriteRequest)][0].instruction == "first person"

        # nothing is accepted by default; accept hunk 1 and apply
        expect(page.locator("#apply-rewrite")).to_be_disabled()
        page.locator('#rewrite-pane input[data-hunk="1"]').check()
        expect(page.locator("#apply-rewrite")).to_be_enabled()
        page.click("#apply-rewrite")
        expect(page.locator("#revisions option")).to_have_count(2)
        expect(page.locator("#revisions option").first).to_have_text("r2 · voice · first person")
        page.click('[data-tab="raw"]')
        expect(page.locator("#raw")).to_contain_text("We use the cache.")
        expect(page.locator("#raw")).to_contain_text("You must fix it.")
        expect(page.locator("#raw")).to_contain_text("The problem is the cache.")

        # the base revision shows its proposal as applied, read-only
        page.locator("#revisions").select_option(label="r1 · fast")
        page.click('[data-tab="rewrite"]')
        expect(page.locator("#rewrite-pane")).to_contain_text("Applied as revision 2")
        expect(page.locator("#rewrite-pane input[type=checkbox]")).to_have_count(0)
        browser.close()
    assert errors == []


def _page(p, url, width=1280):
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": width, "height": 900})
    errors = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url + "/")
    return browser, page, errors


def test_cancel_a_running_pass_in_the_page(server):
    """The Cancel button appears only while a run is in flight; pressing it stops the run,
    keeps no revision, says so calmly, and notes the cancelled run."""
    url, fake = server
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser, page, errors = _page(p, url)
        bad = []
        page.on("response", lambda r: r.status >= 400 and bad.append((r.status, r.url)))
        expect(page.locator("#cancel")).to_be_hidden()
        page.fill("#source", SOURCE)
        fake.delay_s = 30
        page.click("#send")
        expect(page.locator("#cancel")).to_be_visible()
        expect(page.locator("#send")).to_be_disabled()
        page.click("#cancel")
        expect(page.locator("#status")).to_contain_text("Cancelled", timeout=10_000)
        expect(page.locator("#status")).not_to_have_class("error")
        expect(page.locator("#cancel")).to_be_hidden()
        expect(page.locator("#send")).to_be_enabled()
        expect(page.locator("#revisions option")).to_have_count(0)
        expect(page.locator("#cancelled-note")).to_contain_text("Cancelled runs in this session: 1")
        expect(page.locator("#cancelled-note")).to_contain_text("Fast pass")

        # the session still works: the next pass goes through
        fake.delay_s = 0
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(1)
        browser.close()
    # the only failed request is the cancelled pass itself (409)
    assert [s for s, u in bad] == [409] and bad[0][1].endswith("/passes")
    assert errors == [] or all("409" in e for e in errors)


def test_compare_any_two_revisions_in_the_diff_tab(server):
    url, fake = server
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser, page, errors = _page(p, url)
        page.fill("#source", SOURCE)
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(1)
        page.fill("#chat", "add the video part")
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(2)

        page.click('[data-tab="diff"]')
        expect(page.locator("#diff-against")).to_have_value("")  # the source, as before
        # the bar is not inside the pre-wrap diff text (seen in a screenshot: monospace, big gaps)
        assert page.evaluate("getComputedStyle(document.querySelector('.diff-bar')).whiteSpace") == "normal"
        expect(page.locator("#diff del").first).to_contain_text("teh")
        expect(page.locator("#diff .diff-stats")).to_contain_text("Source → revision 2")

        page.locator("#diff-against").select_option(label="r1 · fast")
        expect(page.locator("#diff .diff-stats")).to_contain_text("Revision 1 → revision 2")
        expect(page.locator("#diff del")).to_have_count(0)  # the typo fix is in both
        expect(page.locator("#diff ins").last).to_contain_text("add the video part")

        # viewing r1: it is not offered against itself, and the choice falls back to the source
        page.locator("#revisions").select_option(label="r1 · fast")
        expect(page.locator("#diff-against option")).to_have_count(2)
        expect(page.locator("#diff-against")).to_have_value("")
        expect(page.locator("#diff-against option:checked")).to_have_text("Source")  # shown, not blank
        expect(page.locator("#diff .diff-stats")).to_contain_text("Source → revision 1")
        # and the other direction
        page.locator("#diff-against").select_option(label="r2 · fast · add the video part")
        expect(page.locator("#diff .diff-stats")).to_contain_text("Revision 2 → revision 1")
        expect(page.locator("#diff del").last).to_contain_text("add the video part")
        browser.close()
    assert errors == []


def test_rename_delete_with_confirm_and_restore_a_session(server):
    url, fake = server
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser, page, errors = _page(p, url)
        # two sessions; the second is the one we rename and delete
        page.fill("#source", "keep me\nfirst session")
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(1)
        page.click("#new-session")
        page.wait_for_url("**/?session=2")
        page.fill("#source", "throwaway notes\nsecond")
        page.click("#send")
        expect(page.locator("#revisions option")).to_have_count(1)

        # rename
        page.click("#session-menu summary")
        expect(page.locator("#session-title")).to_have_attribute("placeholder", "throwaway notes")
        page.fill("#session-title", "Video brief")
        page.click("#rename-session")
        expect(page.locator("#session-select option:checked")).to_have_text("#2 · Video brief")
        page.reload()
        expect(page.locator("#session-select option:checked")).to_have_text("#2 · Video brief")

        # delete asks first; "Keep it" changes nothing
        page.click("#session-menu summary")
        expect(page.locator("#delete-confirm")).to_be_hidden()
        page.click("#delete-session")
        expect(page.locator("#delete-confirm")).to_be_visible()
        expect(page.locator("#delete-confirm")).to_contain_text("Video brief")
        expect(page.locator("#delete-confirm")).to_contain_text("7 days")
        page.click("#delete-cancel")
        expect(page.locator("#delete-confirm")).to_be_hidden()
        assert page.evaluate("fetch('/api/sessions').then(r => r.json()).then(s => s.length)") == 2

        # confirmed: the page moves to the other session; the deleted one is restorable
        page.click("#delete-session")
        page.click("#delete-yes")
        page.wait_for_url("**/?session=1")
        expect(page.locator("#session-select option")).to_have_count(1)
        page.click("#session-menu summary")
        item = page.locator("#deleted-list li")
        expect(item).to_have_count(1)
        expect(item).to_contain_text("Video brief")
        expect(item).to_contain_text("restorable until")
        item.locator("button").click()
        page.wait_for_url("**/?session=2")
        expect(page.locator("#session-select option")).to_have_count(2)
        expect(page.locator("#revisions option")).to_have_count(1)  # its revisions came back
        expect(page.locator("#raw")).to_contain_text("throwaway notes")
        browser.close()
    assert errors == []

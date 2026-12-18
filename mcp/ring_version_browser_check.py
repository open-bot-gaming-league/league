"""A headless-browser check of the ring table page as the league serves it,
against a real ring table (-snapshots -local-files) behind the real site:
a signed-in coach seats their own bot from Change Player's "Your bot",
it loads and plays; someone signed out gets a visitor's table, told it is
not saved, with no agent to give a chair to. Run by
mcp/test_ring_version_browser.py; not shipped.

    <python with playwright> ring_version_browser_check.py BASE COOKIES_JSON

COOKIES_JSON: the signed-in browser's cookies, [{name, value, path}].
Exit 0 when every step passes; otherwise it prints the failed step and
exits 1. Chrome: $OBGL_BROWSER_CHROME, else Playwright's own.
"""

import json
import os
import sys
import time


def wait(cond, seconds, why):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.1)
    raise AssertionError(why)


def main():
    from playwright.sync_api import sync_playwright

    base, cookies = sys.argv[1].rstrip("/"), json.loads(sys.argv[2])
    failed = []

    def step(name):
        def run(f):
            try:
                f()
                print("ok  ", name)
            except Exception as e:  # noqa: BLE001 - every failure is reported, then the next step runs
                failed.append(name)
                print("FAIL", name, "-", repr(e))
        return run

    with sync_playwright() as p:
        chrome = os.environ.get("OBGL_BROWSER_CHROME")
        browser = p.chromium.launch(**({"executable_path": chrome} if chrome else {}))
        errors = []

        def page_in(ctx):
            page = ctx.new_page()
            page.set_viewport_size({"width": 1280, "height": 800})
            page.on("pageerror", lambda e: errors.append(str(e)))
            return page

        coach = browser.new_context()
        coach.add_cookies([{"name": c["name"], "value": c["value"], "url": base + c["path"]} for c in cookies])
        page = page_in(coach)
        page.goto(base + "/table/ring/")

        @step("SIGNED IN: the coach's own table, saved: no 'Not saved' line")
        def _():
            wait(lambda: page.locator(".seat .ai button.link").count() == 6, 20, "no Change Player on each chair")
            assert page.locator("#unsaved").is_hidden(), "a signed-in table says it is not saved"

        @step("YOUR BOT: Change Player lists the coach's version, with the help; seating it loads it and it plays")
        def _():
            page.locator(".seat .ai button.link").nth(1).click()
            wait(page.locator("#chair").is_visible, 5, "no Change Player dialog")
            assert page.locator("#chair-yours").is_visible(), "no Your bot picker"
            opts = page.locator("#chair-version option").all_inner_texts()
            assert opts == ["mybot v1"], opts
            assert page.locator("#chair-compile").is_visible(), "no 'Compile your bot and load it here'"
            page.locator("#chair-compile .help-q").click()
            wait(page.locator("#chair-compile .help-text").is_visible, 5, "the help did not open")
            assert "bot submit" in page.locator("#chair-compile .help-text").inner_text()
            page.locator("#chair-version-go").click()
            wait(page.locator("#chair").is_hidden, 5, "the dialog stayed open")
            # The owner stands up, so the table plays on by itself, bots only.
            page.locator(".seat .ai button.link").nth(0).click()
            wait(page.locator("#chair").is_visible, 5, "no Change Player dialog for chair 0")
            page.locator("#chair-bot").select_option("")  # An SDK bot, Random
            page.locator("#chair-bot-go").click()
            wait(lambda: "mybot v1" in page.locator("#score tbody").inner_text(), 90,
                 "mybot v1 never sat down: " + page.locator("#score tbody").inner_text())
            row = [r for r in page.locator("#score tbody tr").all_inner_texts() if r.startswith("mybot v1")][0]
            wait(lambda: int([r for r in page.locator("#score tbody tr").all_inner_texts()
                              if r.startswith("mybot v1")][0].split()[2]) >= 1, 60, "mybot v1 played no hand: " + row)

        visitor = browser.new_context()
        vpage = page_in(visitor)
        vpage.goto(base + "/table/ring/")

        @step("VISITOR: signed out, a table of house bots, 'Not saved - Sign in to keep this table' linked to sign-in")
        def _():
            wait(vpage.locator("#unsaved").is_visible, 20, "no 'Not saved' line")
            link = vpage.locator("#unsaved-link")
            assert link.inner_text() == "Not saved - Sign in to keep this table", link.inner_text()
            href = link.get_attribute("href")
            assert href.startswith("/table/signin") and "keep%3D1" in href, href
            wait(lambda: vpage.locator(".seat .ai button.link").count() == 6, 20, "no Change Player on each chair")

        @step("VISITOR: Change Player offers no agent and no bot of their own")
        def _():
            vpage.locator(".seat .ai button.link").nth(2).click()
            wait(vpage.locator("#chair").is_visible, 5, "no Change Player dialog")
            tos = [b.get_attribute("data-to") for b in vpage.locator("#chair-choices button").all()]
            assert "agent" not in tos and "both" not in tos, tos
            assert vpage.locator("#chair-yours").is_hidden() and vpage.locator("#chair-compile").is_hidden()
            # Sitting down, then their own seat: nothing to choose above the bots; the dialog opens on the bot picker.
            vpage.locator('#chair-choices button[data-to="me"]').click()
            wait(lambda: vpage.locator(".seat.you").count() == 1, 60, "the visitor never sat down")
            vpage.locator(".seat.you .ai button.link").click()
            wait(vpage.locator("#chair").is_visible, 5, "no Change Player dialog on the visitor's own seat")
            assert vpage.locator("#chair-choices button").count() == 0
            assert vpage.evaluate("() => document.activeElement && document.activeElement.id") == "chair-bot"
            vpage.keyboard.press("Escape")

        @step("ERRORS: no script errors")
        def _():
            assert not errors, errors

        browser.close()
    if failed:
        print("failed:", ", ".join(failed))
        sys.exit(1)


if __name__ == "__main__":
    main()

"""A headless-browser check of the league's header on the session pages
(mcp/site/league.js; the table pages' own checks see it on theirs). Run by
mcp/test_site_browser.py, which serves the league with a session
directory and a fake GitHub; not shipped.

    <python with playwright> site_browser_check.py <base URL> [shot dir]

Prints OK or FAIL per step; exit 0 when every step passes.
Chrome: $OBGL_BROWSER_CHROME, else Playwright's own.
"""

import os
import sys

NAV = ["Sessions", "Six-seat table", "Heads-up table"]


def header(page):
    page.wait_for_function("() => !!document.querySelector('header.league-header .lg-who')", timeout=10000)
    return page.evaluate("""() => { const h = document.querySelector('header.league-header');
  return { first: document.body.firstElementChild === h,
           nav: [...h.querySelectorAll('nav a')].map(a => [a.textContent, a.getAttribute('href'), a.classList.contains('lg-here')]),
           who: h.querySelector('.lg-who').textContent,
           latest: (h.querySelector('#league-latest a') || {}).getAttribute ? h.querySelector('#league-latest a').getAttribute('href') : null }; }""")


def main():
    from playwright.sync_api import sync_playwright

    base, shots = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)
    failed, errors = [], []
    with sync_playwright() as p:
        chrome = os.environ.get("OBGL_BROWSER_CHROME")
        browser = p.chromium.launch(**({"executable_path": chrome} if chrome else {}))
        page = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        steps = []

        def step(name):
            def add(fn):
                steps.append((name, fn))
                return fn
            return add

        @step("LIST: the session list, signed in, has the league's header: first on the page, its nav with Sessions marked, who, the latest session")
        def _():
            page.goto(base + "/table/sessions/")
            page.get_by_role("button", name="Continue with GitHub").click()  # the fake GitHub approves
            page.wait_for_url(base + "/table/sessions/")
            got = header(page)
            want = {"first": True, "who": "alice", "latest": "/table/sessions/alices",
                    "nav": [["Sessions", "/table/sessions/", True], ["Six-seat table", "/table/ring/", False],
                            ["Heads-up table", "/table/", False]]}
            assert got == want, got
            if shots:
                page.screenshot(path=os.path.join(shots, "sessions-1280.png"))

        @step("ONE: one session's page has the same header")
        def _():
            page.goto(base + "/table/sessions/alices")
            got = header(page)
            assert got["first"] and got["who"] == "alice" and [n[0] for n in got["nav"]] == NAV and got["nav"][0][2], got

        @step("PHONE: at 390 wide the header's nav and Sign out are wholly on screen")
        def _():
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            inside = page.evaluate("""() => [...document.querySelectorAll('header.league-header nav a, #league-signout')].every(e => {
  const r = e.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= innerWidth && r.top >= 0; })""")
            assert inside, ("the header's nav or Sign out is off a phone's screen", page.evaluate("""() => [...document.querySelectorAll('header.league-header nav a, #league-signout')].map(e => { const r = e.getBoundingClientRect(); return [e.textContent, Math.round(r.left), Math.round(r.right), Math.round(r.top)]; }).concat([[innerWidth, document.querySelector('header.league-header').scrollWidth]])"""))
            if shots:
                page.screenshot(path=os.path.join(shots, "sessions-390.png"))

        @step("SIGNOUT: Sign out signs out: the page asks for sign-in again")
        def _():
            page.set_viewport_size({"width": 1280, "height": 800})
            page.locator("#league-signout").click()
            page.wait_for_url(lambda u: "/login" in u, timeout=10000)

        for name, fn in steps:
            try:
                fn()
                print("OK", name, flush=True)
            except Exception as e:  # noqa: BLE001
                failed.append(name)
                print("FAIL", name, "-", type(e).__name__, str(e).splitlines()[0] if str(e) else "", flush=True)
                break
        if errors:
            failed.append("errors")
            print("FAIL page errors:", errors[:3], flush=True)
        browser.close()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

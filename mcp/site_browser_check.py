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

NAV = ["Sessions", "Six-seat table", "Heads-up table", "Your bots"]  # signed in


def header(page):
    # Who is signed in, and the stats drawn from the session list: a fetch of its own, which can land later.
    page.wait_for_function("() => !!document.querySelector('header.league-header .lg-who')"
                           " && !!document.querySelector('header.league-header #league-latest')", timeout=10000)
    return page.evaluate("""() => { const h = document.querySelector('header.league-header');
  return { first: document.body.firstElementChild === h,
           nav: [...h.querySelectorAll('nav a')].map(a => [a.textContent, a.getAttribute('href'), a.classList.contains('lg-here')]),
           who: h.querySelector('.lg-who').textContent,
           latest: (h.querySelector('#league-latest a') || {}).getAttribute ? h.querySelector('#league-latest a').getAttribute('href') : null }; }""")


# Keys pressed on a focused header link, as the tables' key handlers see them
# (dispatched, so Enter does not also leave the page).
HEADER_KEYS = ["Enter", "r", "f", "c", "k", " "]

# The site's public pages (no sign-in): each in the league's shell. (A ranked
# table's page needs a Go table behind the league: test_table_results.py.)
PUBLIC = ["/", "/news", "/docs/", "/docs/privacy", "/docs/terms", "/table/feedback/"]


def press_on_header(page):
    """Focuses the header's last nav link and sends it HEADER_KEYS; returns the
    focused link's text."""
    return page.evaluate("""keys => { const a = [...document.querySelectorAll('header.league-header nav a')].pop();
  a.focus();
  for (const key of keys) a.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}));
  return document.activeElement === a ? a.textContent : null; }""", HEADER_KEYS)


def header_keeps_focus(page):
    """Redraws the header's stats twice (a session page hands its list on with
    obgl:sessions) with a nav link, then the latest session link, focused:
    returns the data-key focused after each redraw."""
    return page.evaluate("""() => {
  const h = document.querySelector('header.league-header');
  const list = net => ({sessions: [{id: 'focus-check', state: 'done', started: new Date().toISOString(), hands: 100, net_bb: net, hz: 0, progress: 1}]});
  const send = net => dispatchEvent(new CustomEvent('obgl:sessions', {detail: list(net)}));
  const got = [];
  send(5);
  h.querySelector('nav a').focus();
  send(6);
  got.push(document.activeElement.getAttribute('data-key'));
  h.querySelector('[data-key=latest]').focus();
  send(7);
  got.push(document.activeElement.getAttribute('data-key'), h.querySelector('[data-key=latest]').textContent);
  return got; }""")


def copy_works(page, origin, button, code):
    """A Copy button: it fills the clipboard and, with no clipboard, selects the text."""
    text = page.locator(code).inner_text().strip()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
    page.locator(button).click()
    page.wait_for_function("b => document.querySelector(b + ' span').textContent === 'Copied'", arg=button, timeout=3000)
    assert page.evaluate("() => navigator.clipboard.readText()") == text, "Copy did not put the text on the clipboard"
    page.wait_for_function("b => document.querySelector(b + ' span').textContent === 'Copy'", arg=button, timeout=4000)
    page.evaluate("() => Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })")   # as on plain http
    page.evaluate("() => getSelection().removeAllRanges()")
    page.locator(button).click()
    assert page.evaluate("() => getSelection().toString().trim()") == text, "with no clipboard, Copy did not select the text"
    page.wait_for_function("b => document.querySelector(b + ' span').textContent === 'Copy'", arg=button, timeout=4000)
    return text


def downloaded_token(download):
    """A token file from the page: obgl-token.txt, the token and a newline, nothing else."""
    assert download.suggested_filename == "obgl-token.txt", download.suggested_filename
    with open(download.path()) as f:
        data = f.read()
    assert data.startswith("obgl_pt_") and data.endswith("\n") and data.count("\n") == 1, repr(data[:12])
    return data.strip()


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
            said = page.locator("main").inner_text()  # the site's own sign-in, not a third party asking
            assert "Sign in to take advantage of the full range of features." in said and "wants to" not in said, said
            page.get_by_role("button", name="Continue with GitHub").click()  # the fake GitHub approves
            page.wait_for_url(base + "/table/sessions/")
            got = header(page)
            want = {"first": True, "who": "alice", "latest": "/table/sessions/alices",
                    "nav": [["Sessions", "/table/sessions/", True], ["Six-seat table", "/table/ring/", False],
                            ["Heads-up table", "/table/", False], ["Your bots", "/table/bots/", False]]}
            assert got == want, got
            # The league's mark, O13, served beside the header and drawn by it.
            mark = page.evaluate("""async () => { const m = getComputedStyle(document.querySelector('header.league-header .lg-mark'));
  const r = await fetch('/table/site/o13.svg'); return [(m.maskImage || m.webkitMaskImage).includes('/table/site/o13.svg'), r.status, (await r.text()).startsWith('<svg')]; }""")
            assert mark == [True, 200, True], mark
            if shots:
                page.screenshot(path=os.path.join(shots, "sessions-1280.png"))

        @step("BOTS: Your bots, from the header: the program token made (a file for the agent, shown once, Copy), "
              "regenerated and revoked; the ring table's Add AI help; the versions, or why there are none")
        def _():
            page.on("dialog", lambda d: d.accept())  # the page confirms a regenerate and a revoke
            page.locator("header.league-header nav a[data-key=nav-bots]").click()
            page.wait_for_url(base + "/table/bots/")
            got = header(page)
            assert got["first"] and got["who"] == "alice" and [n[0] for n in got["nav"] if n[2]] == ["Your bots"], got
            page.wait_for_function("() => !document.getElementById('token-make-row').hidden", timeout=5000)
            assert page.locator("#token-have").is_hidden(), "a token shown before one was made"
            # The six-seat table is on here: a way for an agent to play beside the user with no token.
            help_ = page.locator("#token-ring-help")
            page.wait_for_function("() => !document.getElementById('token-ring-help').hidden", timeout=5000)
            assert "Add AI help" in help_.inner_text() and help_.locator("a").get_attribute("href") == "/table/ring/"
            # This server keeps no bot submissions: the list says so, as the API does.
            page.wait_for_function("() => document.getElementById('versions-error').textContent !== ''", timeout=5000)
            assert "not set up" in page.locator("#versions-error").inner_text()
            page.locator("#token-label").fill("my bot")
            with page.expect_download(timeout=5000) as dl:
                page.locator("#token-label").press("Enter")
            token = downloaded_token(dl.value)
            page.wait_for_function("() => !document.getElementById('token-new').hidden", timeout=5000)
            assert "workspace folder" in page.locator("#token-new").inner_text()
            page.locator("#token-where summary").click()  # where the file went, per system, and a second download's name
            where = page.locator("#token-where").inner_text()
            assert "Windows:" in where and "macOS:" in where and "obgl-token (1).txt" in where, where
            assert "/table/api/info" in page.locator("#token-check").inner_text()
            page.wait_for_function("() => !document.getElementById('token-have').hidden && document.getElementById('token-name').textContent === 'my bot'",
                                   timeout=5000)
            assert page.locator("#token-make-row").is_hidden(), "Make a token is still offered with a token made"
            page.locator("#token-show summary").click()  # the token as text, too: secondary
            assert copy_works(page, base, "#token-copy", "#token-value") == token
            if shots:
                page.screenshot(path=os.path.join(shots, "bots-1280.png"), full_page=True)
            with page.expect_download(timeout=5000) as dl:
                page.locator("#token-regenerate").click()
            new = downloaded_token(dl.value)
            assert new != token and page.locator("#token-value").text_content().strip() == new
            assert page.locator("#token-have").is_visible() and page.locator("#token-make-row").is_hidden()
            page.locator("#token-revoke").click()
            page.wait_for_function("() => !document.getElementById('token-make-row').hidden", timeout=5000)
            assert page.locator("#token-have").is_hidden() and page.locator("#token-new").is_hidden()
            assert page.locator("#token-error").inner_text() == "", page.locator("#token-error").inner_text()
            # Where submissions are kept, each version is a row (the list as the API gives it).
            listed = "**/table/api/bots"
            page.route(listed, lambda route: route.fulfill(json={"open": "sub-2", "bots": [
                {"name": "alpha", "version": 1, "created_at": 1765000000, "abi": 1},
                {"name": "alpha", "version": 2, "created_at": 1765100000, "abi": 2},
                {"name": "beta", "version": 1, "created_at": 1765200000}]}))
            try:
                page.reload()
                page.wait_for_function("() => !document.getElementById('versions-list').hidden", timeout=5000)
                rows = page.evaluate("() => [...document.querySelectorAll('#versions-list tbody tr')].map(r => [...r.children].map(c => c.textContent))")
                assert [(r[0], r[1], r[3]) for r in rows] == [("alpha", "v1", "Heads-up tables"), ("alpha", "v2", "Six-seat and heads-up tables"),
                                                             ("beta", "v1", "\u2014")], rows
                assert page.locator("#versions-open").is_visible() and page.locator("#versions-none").is_hidden()
            finally:
                page.unroute(listed)
            page.go_back()

        @step("ERROR: a plain-text 500 (a proxy's, or a server's that failed) is said in words with its status, not as a JSON parse error")
        def _():
            listed = "**/table/sessions/api/list"
            page.route(listed, lambda route: route.fulfill(status=500, content_type="text/plain", body="Internal Server Error"))
            try:
                page.goto(base + "/table/sessions/")
                page.wait_for_selector("p.error", timeout=10000)
                said = page.text_content("p.error")
            finally:
                page.unroute(listed)
            assert "HTTP 500" in said and "Try again" in said and "JSON" not in said and "token" not in said, said

        @step("ONE: one session's page has the same header")
        def _():
            page.goto(base + "/table/sessions/alices")
            got = header(page)
            assert got["first"] and got["who"] == "alice" and [n[0] for n in got["nav"]] == NAV and got["nav"][0][2], got

        @step("BOARDS: the finished session's boards: your row on the opponents board, your bb/100 in the pots together, where your hands ended, your results by hand")
        def _():
            page.wait_for_selector("table.board tr.you", timeout=10000)
            got = page.evaluate("""() => {
  const panels = [...document.querySelectorAll('.panel')];
  const find = t => panels.find(p => (p.querySelector('h2') || {}).textContent === t);
  const opp = find('Opponents'), ends = find('Where your hands ended'), made = find('Your results by hand');
  return {heads: [...opp.querySelectorAll('th')].map(e => e.textContent),
          you: [...opp.querySelectorAll('tr.you td')].map(e => e.textContent),
          rows: ends ? [...ends.querySelectorAll('tbody tr')].map(r => r.firstChild.textContent) : null,
          made: made ? [...made.querySelectorAll('tbody tr')].map(r => r.firstChild.textContent) : null};
}""")
            assert "Your bb/100 in those hands" in got["heads"] and got["you"][0] == "You" and got["you"][2].endswith("%"), got
            assert got["rows"] == ["Folded before the flop", "Folded on the flop", "Folded on the turn", "Folded on the river",
                                   "Won, everyone else folded", "Showdown"], got
            assert got["made"] == ["High card", "A pair", "Two pair or better"], got
            if shots:
                page.screenshot(path=os.path.join(shots, "session-boards-1280.png"), full_page=True)

        @step("WAVES: actual tables and hands; a given-up session keeps its recorded hands and has no live cards")
        def _():
            one = "**/table/sessions/api/s/alices"
            given_up = False

            def waves(route):
                body = route.fetch().json()
                s = body["session"]
                s["plan"].update(tables=0, hand_cap=0)
                s["tables"].append({**s["tables"][0], "table": 7, "hands": 0, "state": "loading"})
                if given_up:
                    s.update(state="failed", result=None, progress=0)
                route.fulfill(json=body)

            page.route(one, waves)
            try:
                for given_up in (False, True):
                    page.goto(base + "/table/sessions/alices")
                    page.wait_for_selector("#content .cards")
                    assert page.locator("#content h1").inner_text().endswith(" at 2 tables")
                    assert "80 hands played" in page.locator("#content .sub").inner_text()
                    assert "up to 0" not in page.locator("#content .sub").inner_text()
                    cards = {c.locator(".k").text_content(): c.locator(".v").inner_text()
                             for c in page.locator("#content .card").all()}
                    assert cards["Hands"] == "80" and "Net" in cards and "Net so far" not in cards, cards
                    if given_up:
                        assert cards["Result"] == "Given up" and "Hz" not in cards, cards
            finally:
                page.unroute(one, waves)

        @step("LATE RESULT: a given-up fixed session keeps its final layout and picks up a late result")
        def _():
            detail = page.context.new_page()
            one = "**/table/sessions/api/s/alices"
            published = False

            def fixed(route):
                body = route.fetch().json()
                if not published:
                    body["session"].update(state="failed", result=None, progress=0)
                route.fulfill(json=body)

            try:
                detail.clock.install()
                detail.route(one, fixed)
                detail.goto(base + "/table/sessions/alices")
                detail.get_by_text("Given up", exact=True).wait_for()
                assert detail.get_by_text("Net so far", exact=True).count() == 0
                published = True
                detail.clock.fast_forward(15_000)
                detail.locator("#content .cards").get_by_text("Stopped by", exact=True).wait_for(timeout=4000)
                assert not detail.locator("#content .cards").get_by_text("Given up", exact=True).count()
            finally:
                detail.close()

        @step("LATEST: only sessions with a result count, even when newer rows show a partial score")
        def _():
            got = page.evaluate("""() => {
  const row = (id, state) => ({id, state, started: new Date().toISOString(), hands: 80, net_bb: 6, hz: 1, progress: 0});
  const send = sessions => dispatchEvent(new CustomEvent('obgl:sessions', {detail: {sessions}}));
  const latest = () => document.querySelector('#league-latest');
  const noResult = [row('still-playing', 'running'), row('gave-up', 'failed'), row('not-published', 'unpublished')];
  send([...noResult, row('with-result', 'done')]);
  const href = latest().querySelector('a')?.getAttribute('href');
  send(noResult);
  return [href, latest().textContent];
}""")
            assert got == ["/table/sessions/with-result", "\u2014"], got

        def opponents_board(change):
            """The opponents board drawn from the session's stats as change() leaves them."""
            stats = "**/table/sessions/api/s/alices/stats"

            def edit(route):
                body = route.fetch().json()
                change(body)
                route.fulfill(json=body)
            page.route(stats, edit)
            try:
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("table.board", timeout=10000)
                return page.evaluate("""() => {
  const panels = [...document.querySelectorAll('.panel')];
  const opp = panels.find(p => (p.querySelector('h2') || {}).textContent === 'Opponents');
  return {heads: [...opp.querySelectorAll('th')].map(e => e.textContent),
          rows: [...opp.querySelectorAll('tbody tr')].map(r => [...r.children].map(c => c.textContent)),
          note: opp.querySelector('p.note').textContent,
          ends: panels.some(p => (p.querySelector('h2') || {}).textContent === 'Where your hands ended'),
          made: panels.some(p => (p.querySelector('h2') || {}).textContent === 'Your results by hand')};
}""")
            finally:
                page.unroute(stats)

        @step("OLDBOARDS: boards filed before you, endings, results by hand and together_net read as before: no rate column, note, You row, endings or by-hand panel")
        def _():
            def old(body):
                body.pop("you"), body.pop("endings"), body.pop("made")
                for o in body["opponents"]:
                    for k in ("together_net", "cbet_chances", "cbet", "fcb_chances", "fcb"):
                        o.pop(k)
            got = opponents_board(old)
            assert got["heads"] == ["Bot", "Hands", "VPIP", "PFR", "Pots with you", "Your net against it", "Its net"], got
            assert got["rows"] and all(len(r) == 7 and r[0] != "You" for r in got["rows"]), got
            assert "bb/100" not in got["note"] and not got["ends"] and not got["made"], got

        @step("NOTOGETHER: on new boards an opponent never played together shows a dash, and every row fills the columns")
        def _():
            def none_together(body):
                body["opponents"][0].update(together=0, together_net=0)
            got = opponents_board(none_together)
            assert got["heads"][4:6] == ["C-bet", "Folds to c-bet"] and got["heads"][8] == "Your bb/100 in those hands", got
            assert all(len(r) == 10 for r in got["rows"]) and got["rows"][0][0] == "You" and got["rows"][1][8] == "\u2014", got
            assert got["rows"][0][4].endswith(tuple("0123456789")) and "/" in got["rows"][0][4], got
            assert "C-bet:" in got["note"], got

        @step("NOCBETS: boards filed before the continuation bets have no c-bet columns, You row included")
        def _():
            def no_cbets(body):
                for o in [body["you"], *body["opponents"]]:
                    for k in ("cbet_chances", "cbet", "fcb_chances", "fcb"):
                        o.pop(k)
            got = opponents_board(no_cbets)
            assert "C-bet" not in got["heads"] and len(got["heads"]) == 8 and all(len(r) == 8 for r in got["rows"]), got
            assert got["rows"][0][0] == "You" and "C-bet:" not in got["note"], got

        @step("CREDITS: where sessions cost credits the header shows the balance (its header API answer given here)")
        def _():
            def with_credits(route):
                body = route.fetch().json()
                route.fulfill(json={**body, "credits": 1900})
            page.route("**/table/site/api/header", with_credits)
            page.reload()
            page.wait_for_selector("#league-credits", timeout=10000)
            got = page.evaluate("() => [document.querySelector('#league-credits').innerText, document.querySelector('.lg-credits .lg-k').innerText]")
            assert got == ["1,900", "CREDITS"], got
            if shots:
                page.screenshot(path=os.path.join(shots, "header-credits-1280.png"), clip={"x": 0, "y": 0, "width": 1280, "height": 60})

        @step("FEEDBACK: the header's Feedback opens a box that takes the keys and sends what is typed with this page's address")
        def _():
            page.locator("#league-feedback-open").click()
            page.wait_for_selector("#league-feedback:not([hidden])", timeout=5000)
            focus = page.evaluate("() => document.activeElement.id")
            assert focus == "league-feedback-text", focus
            page.keyboard.type("fold k r")  # the page's own keys stay in the box
            with page.expect_request("**/table/site/api/feedback") as sent:
                page.locator("#league-feedback-send").click()
            body = sent.value.post_data_json
            assert body == {"text": "fold k r", "page": base + "/table/sessions/alices"}, body
            page.wait_for_function("() => document.querySelector('#league-feedback-status').textContent === 'Thanks: sent.'", timeout=5000)
            left = page.evaluate("() => document.querySelector('#league-feedback-text').value")
            assert left == "", left
            if shots:
                page.screenshot(path=os.path.join(shots, "feedback-1280.png"))
            page.keyboard.press("Escape")  # the box has the keys again after a send
            assert page.locator("#league-feedback").is_hidden(), "Escape left the box open"
            focus = page.evaluate("() => document.activeElement.id")
            assert focus == "league-feedback-open", focus

        @step("PHONE: at 390 wide the header's nav, Feedback and Sign out are wholly on screen; the balance goes, as the stats do, and Your bots")
        def _():
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            assert not page.locator("#league-credits").is_visible()
            # Your bots is left out of a phone's nav (no room); every other link stays.
            shown = page.evaluate("() => [...document.querySelectorAll('header.league-header nav a')].filter(a => a.getClientRects().length).map(a => a.textContent)")
            assert shown == NAV[:-1], shown
            inside = page.evaluate("""() => [...document.querySelectorAll('header.league-header nav a:not(.lg-wide), #league-feedback-open, #league-signout')].every(e => {
  const r = e.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= innerWidth && r.top >= 0; })""")
            assert inside, ("the header's nav, Feedback or Sign out is off a phone's screen", page.evaluate("""() => [...document.querySelectorAll('header.league-header nav a, #league-feedback-open, #league-signout')].map(e => { const r = e.getBoundingClientRect(); return [e.textContent, Math.round(r.left), Math.round(r.right), Math.round(r.top)]; }).concat([[innerWidth, document.querySelector('header.league-header').scrollWidth]])"""))
            if shots:
                page.screenshot(path=os.path.join(shots, "sessions-390.png"))

        @step("HOME: signed in, the landing page's header says who, with Sign out")
        def _():
            page.set_viewport_size({"width": 1280, "height": 800})
            page.goto(base + "/")
            page.wait_for_selector("header.league-header .lg-who", timeout=10000)
            got = page.evaluate("() => [document.querySelector('.lg-who').textContent, !!document.querySelector('#league-signout'), !!document.querySelector('#league-signin')]")
            assert got == ["alice", True, False], got
            page.go_back()

        @step("SIGNOUT: Sign out signs out: the page asks for sign-in again")
        def _():
            page.set_viewport_size({"width": 1280, "height": 800})
            page.locator("#league-signout").click()
            page.wait_for_url(lambda u: "/login" in u, timeout=10000)

        @step("FEEDBACKPAGE: signed out, the feedback page opens its box, which names the page it came from; Close goes back there")
        def _():
            page.unroute("**/table/site/api/header")  # CREDITS' answer, which would make a signed-out header signed in
            page.goto(base + "/docs/")
            page.goto(base + "/table/feedback/?from=/docs/")  # as the sign-in page's link opens it, from the page before
            page.wait_for_selector("#league-feedback:not([hidden])", timeout=5000)
            focus = page.evaluate("() => document.activeElement.id")
            assert focus == "league-feedback-text", focus
            page.keyboard.type("hello")
            with page.expect_request("**/table/site/api/feedback") as sent:
                page.locator("#league-feedback-send").click()
            assert sent.value.post_data_json == {"text": "hello", "page": base + "/docs/"}, sent.value.post_data_json
            page.wait_for_function("() => document.querySelector('#league-feedback-status').textContent === 'Thanks: sent.'", timeout=5000)
            if shots:
                page.screenshot(path=os.path.join(shots, "feedback-page-1280.png"))
            page.locator("#league-feedback-cancel").click()  # Close: back to the page it came from
            page.wait_for_url(base + "/docs/", timeout=5000)

        @step("PUBLIC: signed out, every public page has the league's header first (nav, Feedback, Sign in) on the dark shell, and fits a phone")
        def _():
            for path in PUBLIC:
                page.set_viewport_size({"width": 1280, "height": 800})
                page.goto(base + path)
                try:
                    page.wait_for_selector("header.league-header #league-signin", timeout=10000)
                except Exception as e:
                    raise AssertionError(f"{path}: no header with Sign in") from e
                got = page.evaluate("""() => { const h = document.querySelector('#league-header');
  return { first: document.body.firstElementChild === h, feedback: !!h.querySelector('#league-feedback-open'),
           signin: h.querySelector('#league-signin').getAttribute('href'), nav: h.querySelectorAll('nav a').length,
           brand: h.querySelector('.lg-brand').getAttribute('href'), sessions: !!h.querySelector('nav a[href="/table/sessions/"]'),
           bg: getComputedStyle(document.body).backgroundColor }; }""")
                assert got["sessions"] and got["brand"] == "/", (path, got)  # with Sessions on, signed out the brand still goes home
                assert got["first"] and got["feedback"] and got["signin"].startswith("/table/signin") and got["nav"] >= 1, (path, got)
                assert got["bg"] == "rgb(13, 17, 23)", (path, got["bg"])  # the shell's dark page, not the plain white one
                page.set_viewport_size({"width": 390, "height": 844})
                page.wait_for_timeout(100)
                fits = page.evaluate("""() => [...document.querySelectorAll('header.league-header nav a, #league-feedback-open, #league-signin')]
  .every(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= innerWidth; })""")
                assert fits, (path, "the header is off a phone's screen")
                if shots:
                    page.screenshot(path=os.path.join(shots, "public" + path.replace("/", "_") + "-390.png"))
            page.set_viewport_size({"width": 1280, "height": 800})
            if shots:
                page.goto(base + "/docs/privacy")
                page.wait_for_selector("header.league-header #league-signin", timeout=10000)
                page.screenshot(path=os.path.join(shots, "public-privacy-1280.png"))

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

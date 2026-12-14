"""A headless-browser check of the dev sign-in (oauth/idp.py, DevIdP), as a
person on the local stack does it: open the site's live table, follow
Sign in, choose the dev sign-in, type a name, and land signed in with
that name in the league's header. Run by mcp/test_dev_signin_browser.py
against an in-process server; against a running local stack
(deploy/local/run.sh) by hand. Not shipped.

    <python with playwright> dev_signin_browser_check.py <base URL> [name]

Prints OK or FAIL; exit 0 when it passes.
Chrome: $OBGL_BROWSER_CHROME, else Playwright's own.
"""

import os
import sys
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright


def main():
    base, name = sys.argv[1].rstrip("/"), (sys.argv[2] if len(sys.argv) > 2 else "tester")
    errors = []
    with sync_playwright() as p:
        chrome = os.environ.get("OBGL_BROWSER_CHROME")
        browser = p.chromium.launch(**({"executable_path": chrome} if chrome else {}))
        page = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.goto(base + "/table/signin?next=/table/bots/")
            page.wait_for_url("**/login?**", timeout=10000)
            assert page.get_by_role("heading", name="Sign in").count() == 1, page.content()[:2000]
            page.get_by_role("button", name="Continue with a local name (dev sign-in)").click()
            page.wait_for_url("**/login/dev/name?**", timeout=10000)
            page.get_by_label("Name").fill(name)
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url("**/table/bots/**", timeout=10000)
            page.wait_for_selector("header.league-header .lg-who", timeout=10000)
            who = page.locator("header.league-header .lg-who").inner_text().strip()
            assert who == name, (who, name)
            assert page.locator("#league-signout").count() == 1, "no Sign out"
            assert urlparse(page.url).netloc == urlparse(base).netloc, page.url
            assert not errors, errors
            print(f"OK dev sign-in: {name} signed in at {page.url}, the header says {who!r}")
            return 0
        except Exception as e:
            print(f"FAIL dev sign-in: {e!r} at {page.url}")
            return 1
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())

"""The landing page's layout at every window, a slow check run on demand and when its layout changes (the regular
site_browser_check.py tries the shapes and the windows where it has broken before). Run by
mcp/test_landing_sweep.py; not shipped.

    $OBGL_LEAGUE_CONNECTOR=<address> <python with playwright> landing_sweep_check.py <base URL>

Prints each window that fails, and exit 0 when none does. Chrome: $OBGL_BROWSER_CHROME, else Playwright's own.
"""

import os
import sys

from site_browser_check import name_league_connector, windows_wrong

# Every 10 px from where the phone's layout ends to 1920 px wide by every 20 px from 380 to 940 px tall; each width
# where the layout changes, one px either side, at every height; and every height from 560 to 700 px (where the
# table reaches its least height, and a short window puts the heading under the table) at every 40 px of width: a
# grid alone lets a gap at a breakpoint hide between its steps. Then a phone's widths, and windows under 380 px tall
# (where the table is at its least height), where the heading need not show.
LAYOUT_W = (641, 861)  # the first width of each layout past the phone's (server.LANDING_STYLE)
WINDOWS = sorted({(w, h) for w in range(641, 1921, 10) for h in range(380, 941, 20)}
                 | {(w, h) for e in LAYOUT_W for w in (e - 1, e, e + 1) if w >= 641 for h in range(380, 941)}
                 | {(w, h) for w in range(641, 1921, 40) for h in range(560, 701)}
                 | {(w, h) for w in (*range(320, 641, 10), 639, 640) for h in range(480, 941, 20)}
                 | {(w, h) for w in range(641, 1921, 40) for h in range(300, 380, 4)})


def main():
    from playwright.sync_api import sync_playwright

    base = sys.argv[1]
    with sync_playwright() as p:
        chrome = os.environ.get("OBGL_BROWSER_CHROME")
        browser = p.chromium.launch(**({"executable_path": chrome} if chrome else {}))
        page = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
        page.goto(base + "/")
        page.wait_for_selector(".ways-h")
        name_league_connector(page)
        below, overlaps = windows_wrong(page, WINDOWS)
        browser.close()
    for w, h in below:
        print(f"BELOW {w}x{h}: 'How do you want to play?' below the fold", flush=True)
    for w, h, clear, narrow in overlaps:
        print(f"OVER {w}x{h}:" + ("" if clear else " the table over what follows") + ("" if narrow else " a sideways scroll"), flush=True)
    print(f"{len(WINDOWS)} windows, {len(below) + len(overlaps)} wrong", flush=True)
    sys.exit(1 if below or overlaps else 0)


if __name__ == "__main__":
    main()

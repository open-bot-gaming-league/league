"""The league's header: one component on every page of the site (the
session pages, Your bots, the six-seat table, the feedback page, and the reading pages: landing, docs, news, legal). Its
files are site/league.js and site/league.css (league.js says what it
shows; league.css also styles a reading page, body.lg-page), served at
/table/site/ with the league's mark (o13.svg) (account_web.py). The session,
Your bots, feedback and reading pages (pages.render) name them in their own HTML; the
tables' pages are the Go tables' own, so the league's proxy
adds them (with_league_header). Standard library only: the browser checks
use it to serve the pages as the league does."""

from pathlib import Path

SITE_PATH = "/table/site"
SITE_STATIC = Path(__file__).parent / "site"
MARK = Path(__file__).parent / "oauth" / "marks" / "o13.svg"  # the league's mark (marks/README.md)
# What /table/site/<name> serves, by name.
SITE_FILES = {"league.js": SITE_STATIC / "league.js", "league.css": SITE_STATIC / "league.css", "o13.svg": MARK,
              "help.js": SITE_STATIC / "help.js", "help.css": SITE_STATIC / "help.css",  # help: a (?) bubble, for any page
              "newsession.js": SITE_STATIC / "newsession.js", "newsession.css": SITE_STATIC / "newsession.css",  # New session (Sessions, Your bots)
              "ways.css": SITE_STATIC / "ways.css",  # the ways into the league and their icons (landing page, its table)
              "fish-table.json": SITE_STATIC / "fish-table.json"}  # the landing page's recorded table (REPLAY_PATH)
# A recorded table to replay, for any page to frame (the landing page): the six-seat table's own page
# (poker/arena/cmd/ringtable/static, the image keeps it at the same path) played back from a recording
# with no server behind it (its replay.js; ?replay= names the recording, one of SITE_FILES). Its files
# by name, the cards' among them; REPLAY_PATH + "/" is the page.
REPLAY_PATH = "/table/replay"
RING_PAGE = Path(__file__).parent.parent / "poker" / "arena" / "cmd" / "ringtable" / "static"
REPLAY_FILES = {name: RING_PAGE / name for name in ("index.html", "ring.js", "ring.css", "cardmotion.js", "sizing.js", "replay.js", "logo.svg")} \
    | {"cards/" + p.name: p for p in sorted((RING_PAGE / "cards").glob("*.svg"))}
# The table the landing page shows: six house bots, recorded (ringtable -record).
LANDING_TABLE = "fish-table.json"
# The Feedback box on a page of its own, for the pages without the header (feedback.py).
FEEDBACK_PATH = "/table/feedback"
FEEDBACK_PAGE = SITE_STATIC / "feedback.html"


def with_league_header(page: bytes, here: str) -> bytes:
    """A table's page with the league's header in its <head>, `here`
    naming the page for the nav (ring)."""
    head = b"<head>"
    assert page.count(head) == 1, "the page has no single <head>"
    tags = (f'\n<link rel="stylesheet" href="{SITE_PATH}/league.css">'
            f'\n<script src="{SITE_PATH}/league.js" data-here="{here}" defer></script>')
    return page.replace(head, head + tags.encode(), 1)

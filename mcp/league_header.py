"""The league's header: one component on every page of the site (the
session pages, the six-seat table, the heads-up table). Its files are
site/league.js and site/league.css (league.js says what it shows), served
at /table/site/ (table_web.py). The session pages name them in their own
HTML; the tables' pages are the Go tables' own, so the league's proxy adds
them (with_league_header). Standard library only: the browser checks use
it to serve the pages as the league does."""

from pathlib import Path

SITE_PATH = "/table/site"
SITE_STATIC = Path(__file__).parent / "site"
SITE_FILES = ("league.js", "league.css")


def with_league_header(page: bytes, here: str) -> bytes:
    """A table's page with the league's header in its <head>, `here`
    naming the page for the nav (ring, hu)."""
    head = b"<head>"
    assert page.count(head) == 1, "the page has no single <head>"
    tags = (f'\n<link rel="stylesheet" href="{SITE_PATH}/league.css">'
            f'\n<script src="{SITE_PATH}/league.js" data-here="{here}" defer></script>')
    return page.replace(head, head + tags.encode(), 1)

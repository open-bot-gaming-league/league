"""The HTML page shell the server-rendered reading pages use (landing,
docs index, legal pages, news, a ranked table's page without results): the
league's shell where the league serves its header, else a plain page.
The sign-in page has its own look (oauth/web.py). Callers escape their
own content."""

from urllib.parse import quote

from league_header import FEEDBACK_PATH, SITE_PATH

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:40rem;margin:2rem auto;padding:0 1rem}}{style}</style>
</head><body>
{body}
</body></html>
"""


SMALL_STYLE = ".small{font-size:.875rem;color:#555}"

# The legal pages (served by server.py from docs/PRIVACY.md, docs/TERMS.md):
# (docs() name, URL path, link text).
LEGAL_PAGES = (
    ("privacy", "/docs/privacy", "Privacy Policy"),
    ("terms", "/docs/terms", "Terms of Service"),
)


def legal_link(name: str, attrs: str = "") -> str:
    """The link to one legal page by docs() name. attrs goes inside the <a>
    tag (e.g. to open in a new tab)."""
    _, path, label = next(page for page in LEGAL_PAGES if page[0] == name)
    return f'<a href="{path}"{attrs}>{label}</a>'


def legal_links(exclude: str | None = None) -> str:
    """Links to the legal pages, `exclude` (a docs() name) left out."""
    return " &middot; ".join(legal_link(name) for name, _, _ in LEGAL_PAGES if name != exclude)


def feedback_link(here: str) -> str:
    """The link to the Feedback box's own page (account_web.py), for a page
    without the league's header, from the page at path `here`, which it
    names as the page the feedback is about. It is served only where the
    league's table is (OAuth on)."""
    return f'<a href="{FEEDBACK_PATH}/?from={quote(here, safe="/")}">Feedback</a>'


# The same page in the league's shell: the league's header (league.js:
# nav, who is signed in, Feedback) and its dark reading style
# (league.css, body.lg-page), the files /table/site/ serves.
SHELL_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="{site}/league.css">
<script src="{site}/league.js" data-here="{here}" defer></script>
<style>{style}</style>
</head><body class="lg-page">
<main class="lg-main">
{body}
</main>
</body></html>
"""


def render(title: str, body: str, style: str = "", here: str | None = None) -> str:
    """A reading page. here: in the league's shell, `here` naming the page
    for the header's nav; only where the league serves its header (the
    table's routes, so with OAuth on). None: the plain page."""
    if here is None:
        return PAGE.format(title=title, body=body, style=style)
    return SHELL_PAGE.format(title=title, body=body, style=style, here=here, site=SITE_PATH)

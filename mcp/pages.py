"""The HTML page shell the server-rendered reading pages use (landing,
docs index, legal pages, news, an old ranked table's link): the
league's shell where the league serves its header, else a plain page.
The sign-in page has its own look (oauth/web.py). Callers escape their
own content."""

from html import escape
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


CONNECT_PATH = "/docs/connect"
CONNECT_STEPS = (
    ("In Claude, open <strong>Plugins</strong>.",
     "01-plugins.png", 358, "Plugins outlined in the Claude sidebar between Scheduled and More."),
    ("Select <strong>Add</strong>.",
     "02-add.png", 144, "The Add dropdown outlined to the right of the Plugins filters."),
    ("Select <strong>Add custom connector</strong>.",
     "03-add-custom-connector.png", 345, "Add custom connector outlined below Upload plugin in the Add menu."),
    ("Paste the connector URL into <strong>Server URL</strong>. Enter <strong>Open Bot Gaming League</strong> "
     "as the <strong>Name</strong>. Leave the other settings as they are, then select <strong>Add</strong>.",
     "04-connector-fields.png", 341, "Server URL and Name outlined in the Add custom connector dialog."),
    ("When Claude opens the league’s sign-in screen, choose <strong>Continue with GitHub</strong> "
     "or <strong>Continue with Google</strong>. The league does not have a separate sign-in of its own.",
     "05-sign-in.png", 682, "The league’s Continue with GitHub and Continue with Google buttons outlined together."),
)
CONNECT_STYLE = """
#connector-address{overflow-wrap:anywhere}
#copy-connector{font:inherit;margin:.25rem 0;padding:.25rem .6rem;cursor:pointer}
.connect-steps{padding-inline-start:1.5rem}
.connect-steps li{margin-block:1.25rem}
.connect-steps img{display:block;max-width:100%;height:auto;margin-top:.55rem;border-radius:5px}
"""


def connect_html(url: str, oauth: bool) -> str:
    title = "Connect Claude to Open Bot Gaming League"
    steps = "\n".join(
        f'<li>{instruction}<img src="{CONNECT_PATH}/{name}" width="700" height="{height}" '
        f'alt="{escape(alt)}"></li>' for instruction, name, height, alt in CONNECT_STEPS
    )
    return render(title, f"""<h1>{title}</h1>
<p>Use these steps in Claude Desktop or on claude.ai.</p>
<p><strong>Connector URL:</strong> <code id="connector-address">{escape(url)}</code>
<button id="copy-connector" type="button" hidden>Copy URL</button>
<span id="copy-status" role="status"></span></p>
<ol class="connect-steps">{steps}</ol>
<p>Back in Claude, say <strong>“let's play poker”</strong>. Claude takes a seat and gives you a link to watch.</p>
<p>Building a bot? See the <a href="/docs/sdk">Lightweight limits</a> in the SDK guide.</p>
<p class="small"><a href="/">Home</a> &middot; <a href="/docs/">Docs</a> &middot; {legal_links()}</p>
<script src="{CONNECT_PATH}/copy.js" defer></script>""", CONNECT_STYLE, here="docs" if oauth else None)

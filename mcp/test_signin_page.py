"""The sign-in pages' look (oauth/web.py): the league's mark and Google's
mark (GitHub's button is text only), inlined from oauth/marks/ (their sources and checksums
are in the README there), with nothing the page would fetch."""

import os
import re
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from oauth import web  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MARKS = os.path.join(HERE, "oauth", "marks")


def _provider(*names, allowlist=False):
    labels = {"github": "GitHub", "google": "Google"}
    return SimpleNamespace(idps={n: SimpleNamespace(name=n, label=labels[n]) for n in names},
                           allowlist=SimpleNamespace(on=allowlist))


def test_the_league_mark_is_the_ring_tables_mark():
    with open(os.path.join(MARKS, "o13.svg"), "rb") as a, \
            open(os.path.join(HERE, "..", "poker", "arena", "cmd", "ringtable", "static", "logo.svg"), "rb") as b:
        assert a.read() == b.read()


def test_googles_button_carries_googles_mark_unchanged_and_githubs_is_text():
    page = web.sign_in_page(_provider("github", "google"), "req", "Claude", "claude.ai")
    buttons = re.findall(r'<button class="(\w+)">(.*?)</button>', page, re.S)
    assert [cls for cls, _ in buttons] == ["idp", "idp", "cancel"]
    assert [label for _, label in buttons[0::2]] == ["Continue with GitHub", "Cancel"]  # text only
    assert buttons[1][1].endswith("Continue with Google")
    # The Google "G" as Google's dark button ships it, without the button's own outline.
    with open(os.path.join(MARKS, "google-signin-dark-square.svg"), encoding="utf-8") as f:
        g = f.read().strip()
    for piece in re.findall(r"<path d=\"M29\.3987[^>]*>|<ellipse[^>]*>|conic-gradient\([^)]*\)[^;]*", g):
        assert piece in buttons[1][1], piece[:60]
    assert 'stroke="#8E918F"' not in buttons[1][1]  # the outline is the HTML button's, in the page's style


def test_both_provider_buttons_look_alike_in_googles_dark_theme():
    rule = re.search(r"\.idp\{([^}]*)\}", web._STYLE).group(1)
    for need in ("background:#131314", "color:#e3e3e3", "border:1px solid #8e918f", "height:40px", "500 14px/20px"):
        assert need in rule, need


def test_no_page_of_the_flow_fetches_anything():
    page = web.sign_in_page(_provider("github", "google", allowlist=True), "req", None, "claude.ai")
    doc = web.league_page("Sign in", page).body.decode()
    assert "<img" not in doc and "<script" not in doc and "url(" not in doc.replace("url(#", "")
    assert not re.search(r"https?://", doc)


def test_the_sites_own_pages_get_the_sites_sign_in_not_a_third_partys():
    """The table and session pages sign in as SITE_CLIENT_ID: the page reads
    as the site's own sign-in, with no "<client> wants to play" line and no
    "you go back to"; any other client is still named, with where it goes."""
    own = web.sign_in_page(_provider("github", "google"), "req", "Example Client", "league.example", web.SITE_CLIENT_ID)
    assert "<h1>Sign in</h1>" in own and f'<p class="who">{web.SITE_SIGN_IN}</p>' in own
    assert "wants to" not in own and "go back to" not in own and "Example Client" not in own
    other = web.sign_in_page(_provider("github", "google"), "req", "Example Client", "claude.ai", "a-registered-client")
    assert "<strong>Example Client</strong> wants to play at Open Bot Gaming League for you" in other and "<strong>claude.ai</strong>" in other
    assert web.SITE_SIGN_IN not in other
    assert web.SITE_SIGN_IN == "Sign in to take advantage of the full range of features."


def test_the_table_signs_in_as_the_sites_own_client():
    import account_web

    assert account_web.TABLE_CLIENT_ID == web.SITE_CLIENT_ID


def test_the_sign_in_page_links_feedback():
    """The sign-in page has no league header: it links the feedback page,
    naming itself, without its request id."""
    page = web.sign_in_page(_provider("github"), "req", None, "claude.ai")
    assert '<a href="/table/feedback/?from=/login">Feedback</a>' in page

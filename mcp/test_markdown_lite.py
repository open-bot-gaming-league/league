"""markdown_lite.py: the renderer behind /docs/privacy and /docs/terms.
Pure functions; no server. Run: python -m pytest mcp/test_markdown_lite.py -q
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from markdown_lite import render_markdown


DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def test_headings_paragraphs_and_the_title():
    title, body = render_markdown("# The *Title*\n\n## 1. Part\n\nOne\ntwo.\n\nThree.")
    assert title == "The Title"
    assert body == "<h1>The <em>Title</em></h1>\n<h2>1. Part</h2>\n<p>One two.</p>\n<p>Three.</p>"


def test_bold_can_span_a_whole_paragraph():
    _, body = render_markdown('**All of it, "quoted" and US$100, in one paragraph.\nOn two lines.**')
    assert body == "<p><strong>All of it, &quot;quoted&quot; and US$100, in one paragraph. On two lines.</strong></p>"


def test_bullet_list():
    _, body = render_markdown("- **a:** x\n- b")
    assert body == "<ul>\n<li><strong>a:</strong> x</li>\n<li>b</li>\n</ul>"


def test_inline_code_links_and_escaping():
    _, body = render_markdown('A `<b> *x*` and [site](https://e.com/a?b=1&c=2) & "q".')
    assert "<code>&lt;b&gt; *x*</code>" in body  # nothing inside a code span is markup
    assert '<a href="https://e.com/a?b=1&amp;c=2">site</a>' in body
    assert "&amp; &quot;q&quot;." in body


def test_markup_in_text_cannot_inject_html():
    _, body = render_markdown("<script>alert(1)</script> [x](javascript:alert(1))")
    assert "<script>" not in body and "<a " not in body


@pytest.mark.parametrize("text", ["| a | b |", "# h\ntext", "- a\n# h", "1. a\nb", "```\nnever closed", "\tcode", "  stray"])
def test_unsupported_markdown_is_refused_not_misrendered(text):
    with pytest.raises(ValueError):
        render_markdown(text)


def test_numbered_list_with_nested_bullets_a_quote_and_code():
    _, body = render_markdown("1. **One:** x\n   - a\n   - b\n2. Two:\n\n   > said\n   > here\n\n       go run .\n\n   After.")
    assert body == ("<ol>\n<li><p><strong>One:</strong> x</p>\n<ul>\n<li>a</li>\n<li>b</li>\n</ul></li>\n"
                    "<li><p>Two:</p>\n<blockquote>\n<p>said here</p>\n</blockquote>\n<pre><code>go run .</code></pre>\n<p>After.</p></li>\n</ol>")


def test_a_tight_list_keeps_its_items_bare():
    _, body = render_markdown("1. one\n2. two")
    assert body == "<ol>\n<li>one</li>\n<li>two</li>\n</ol>"


def test_code_blocks_fenced_or_indented_are_text():
    _, body = render_markdown("Run:\n\n```yaml\n  - a: <b> **x**\n```\n\n    $ echo *y*\n\nDone.")
    assert body == ("<p>Run:</p>\n<pre><code>  - a: &lt;b&gt; **x**</code></pre>\n<pre><code>$ echo *y*</code></pre>\n<p>Done.</p>")


def test_bare_addresses_are_links_without_their_trailing_punctuation():
    _, body = render_markdown("See https://e.com/a/ (or https://e.com/b). Not `https://e.com/c`.")
    assert '<a href="https://e.com/a/">https://e.com/a/</a> (or <a href="https://e.com/b">https://e.com/b</a>).' in body
    assert "<code>https://e.com/c</code>" in body


def test_links_can_be_mapped():
    to = {"https://e.com/docs/SDK.md": "/docs/sdk"}
    _, body = render_markdown("[SDK](https://e.com/docs/SDK.md) and https://e.com/docs/SDK.md", lambda h: to.get(h, h))
    assert body == '<p><a href="/docs/sdk">SDK</a> and <a href="/docs/sdk">https://e.com/docs/SDK.md</a></p>'


@pytest.mark.parametrize("name", ["README.md", "docs/CODING-AGENT.md", "docs/SDK.md", "docs/PRIVACY.md", "docs/TERMS.md", "docs/NEWS.md"])
def test_every_document_shown_as_a_page_renders(name):
    with open(os.path.join(DOCS, name), encoding="utf-8") as f:
        title, body = render_markdown(f.read())
    assert title and body.startswith("<h1>")

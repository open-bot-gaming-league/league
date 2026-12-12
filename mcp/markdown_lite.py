"""A small markdown-to-HTML renderer for the documents the site shows as
pages (the legal pages, the news, and the docs for people: README,
CODING-AGENT, SDK), so the server needs no markdown package.

It handles what those documents use: `#`..`###` headings, paragraphs,
`- ` and `1. ` lists (nested by indentation, an item holding paragraphs,
quotes and code), `> ` quotes, code blocks (fenced with three backticks,
or indented four spaces), **bold**, *italic*, `code`, [text](url) links
and bare https:// addresses. Anything else (tables, a heading inside a
block, a line that continues an item without its indentation) raises
ValueError instead of rendering wrong: add support here, with a test, when
a document needs it.
"""

import html
import re

_HEADING = re.compile(r"^(#{1,3}) (.+)$")
_ITEM = re.compile(r"^(?:(- )|(\d+)[.)] )(.*)$")  # a bullet, or a number: what follows the marker
_FENCE = re.compile(r"^```[\w-]*$")
_CODE = re.compile(r"`([^`]+)`")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_URL = re.compile(r"https?://[^\s<>\"]+[^\s<>\".,;:!?)\'&]")  # bare, its trailing punctuation left out
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"\*(.+?)\*")
_SAFE_HREF = re.compile(r"^(https?://|mailto:|/|#)")


def _inline(text: str, href=lambda h: h) -> str:
    """One line of text as HTML: escaped, then its markup. href maps a
    link's address (render_markdown's links)."""
    text = html.escape(text)
    kept: list[str] = []

    def keep(s: str) -> str:
        kept.append(s)
        return f"\0{len(kept) - 1}\0"

    def link(m: re.Match) -> str:
        url = html.unescape(m.group(2))
        if not _SAFE_HREF.match(url):
            return m.group(0)
        return keep(f'<a href="{html.escape(href(url))}">{m.group(1)}</a>')

    text = _CODE.sub(lambda m: keep(f"<code>{m.group(1)}</code>"), text)  # code first: nothing in it is markup
    text = _LINK.sub(link, text)
    text = _URL.sub(lambda m: keep(f'<a href="{html.escape(href(html.unescape(m.group(0))))}">{m.group(0)}</a>'), text)
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    text = _ITALIC.sub(r"<em>\1</em>", text)
    while "\0" in text:  # a link's text may hold a code span
        text = re.sub(r"\0(\d+)\0", lambda m: kept[int(m.group(1))], text)
    return text


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _blocks(lines: list[str], href, top: bool) -> list[str]:
    """The HTML blocks of lines (already free of their container's
    indentation). top: the document itself, where headings may stand."""
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("\t") or line.lstrip().startswith("|"):
            raise ValueError(f"markdown not supported by the page renderer: {line!r}")
        if _indent(line) >= 4:  # indented code: until a line indented less, blank lines inside kept
            code: list[str] = []
            while i < n and (not lines[i].strip() or _indent(lines[i]) >= 4):
                code.append(lines[i][4:])
                i += 1
            while code and not code[-1].strip():
                code.pop()
            out.append("<pre><code>" + html.escape("\n".join(code)) + "</code></pre>")
            continue
        if _indent(line):
            raise ValueError(f"an indented line belongs to nothing above it: {line!r}")
        if _FENCE.match(line):
            end = next((j for j in range(i + 1, n) if lines[j].rstrip() == "```"), None)
            if end is None:
                raise ValueError(f"a code fence is never closed: {line!r}")
            out.append("<pre><code>" + html.escape("\n".join(lines[i + 1:end])) + "</code></pre>")
            i = end + 1
            continue
        heading = _HEADING.match(line)
        if heading:
            if not top:
                raise ValueError(f"a heading inside a list or quote: {line!r}")
            if i + 1 < n and lines[i + 1].strip():
                raise ValueError(f"heading must stand alone: {line!r}")
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2), href)}</h{level}>")
            i += 1
            continue
        if line.startswith(">"):
            quote: list[str] = []
            while i < n and lines[i].startswith(">"):
                quote.append(re.sub(r"^> ?", "", lines[i]))
                i += 1
            out.append("<blockquote>\n" + "\n".join(_blocks(quote, href, False)) + "\n</blockquote>")
            continue
        item = _ITEM.match(line)
        if item:
            i = _list(lines, i, href, out)
            continue
        para: list[str] = []
        while i < n and lines[i].strip():
            if para and (_ITEM.match(lines[i]) or lines[i].startswith(">") or _FENCE.match(lines[i])):
                break  # a list, a quote or a fence may start right under a paragraph's last line
            if _indent(lines[i]) or lines[i].startswith("#"):
                raise ValueError(f"a paragraph line that starts something else: {lines[i]!r}")
            para.append(lines[i])
            i += 1
        out.append(f"<p>{_inline(' '.join(para), href)}</p>")
    return out


def _list(lines: list[str], i: int, href, out: list[str]) -> int:
    """The list starting at lines[i] (ul or ol, by its first marker) into
    out; the index after it. An item's own lines are indented past its
    marker; a blank line between items makes them paragraphs, as GitHub does."""
    ordered = _ITEM.match(lines[i]).group(2) is not None
    items: list[list[str]] = []
    loose = False
    n = len(lines)
    while i < n:
        m = _ITEM.match(lines[i])
        if not m or (m.group(2) is not None) != ordered:
            break
        width = len(lines[i]) - len(m.group(3))  # the marker and its space
        body = [m.group(3)]
        i += 1
        while i < n:
            if lines[i].strip() and _indent(lines[i]) < width:
                if not _ITEM.match(lines[i]):
                    raise ValueError(f"a line continues a list item without its indentation: {lines[i]!r}")
                break
            if not lines[i].strip():  # a blank: the item goes on only if an indented line follows
                j = i
                while j < n and not lines[j].strip():
                    j += 1
                if j == n or _indent(lines[j]) < width:
                    break
                loose = True
            body.append(lines[i][width:])
            i += 1
        items.append(body)
        j = i
        while j < n and not lines[j].strip():
            j += 1
        if j < n and j > i:
            nxt = _ITEM.match(lines[j])
            if nxt and (nxt.group(2) is not None) == ordered:
                loose = True
                i = j
    tag = "ol" if ordered else "ul"
    rendered = []
    for body in items:
        blocks = _blocks(body, href, False)
        if not loose and blocks and blocks[0].startswith("<p>"):
            blocks[0] = blocks[0][3:-4]  # a tight list's text stands in the item, as the legal pages have it
        rendered.append("<li>" + "\n".join(blocks) + "</li>")
    out.append(f"<{tag}>\n" + "\n".join(rendered) + f"\n</{tag}>")
    return i


def render_markdown(text: str, href=lambda h: h) -> tuple[str, str]:
    """(title, body HTML): the title is the first heading's text. href maps
    each link's address (a page that has an HTML twin, say)."""
    lines = text.strip("\n").split("\n")
    first = next((m for m in map(_HEADING.match, lines) if m), None)
    title = re.sub(r"[*`]", "", first.group(2)) if first else ""
    return title, "\n".join(_blocks([ln.rstrip() for ln in lines], href, True))

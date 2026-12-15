"""doc_address.py: the address the league's documents name, and the
rewrite that makes a document served elsewhere (staging, a local stack)
name that server instead; and where a document's links to other files in
the repository go when a server serves it. Standard library only:
deploy/local/smoke.py imports it to compare a served document with the
repo's."""

import posixpath
import re

LEAGUE = "https://obgl.truemirrorgames.com"  # the public league's address, as the documents name it
GITHUB = "https://github.com/open-bot-gaming-league/league"  # the repository, on GitHub

# The repository's documents a server serves, by their path in the
# repository -> the file name it serves each at, /docs/<name>.
SERVED = {
    "README.md": "README.md",
    "docs/AGENTS.md": "AGENTS.md",
    "docs/WAYS-TO-PLAY.md": "WAYS-TO-PLAY.md",
    "docs/PRIVACY.md": "PRIVACY.md",
    "docs/TERMS.md": "TERMS.md",
    "docs/SDK.md": "SDK.md",
    "docs/NEWS.md": "NEWS.md",
    "docs/CODING-AGENT.md": "CODING-AGENT.md",
}

# A markdown link's target: ](target) with no space in it.
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def linked(target: str, source: str, here: str) -> str:
    """Where a link in the document at `source` (its path in the
    repository) goes when a server at `here` serves the document. A link
    to another file in the repository is written relative to the
    document, as GitHub reads it; served, it goes to the server's own copy
    of a served document (here/docs/<name>, or the docs index for docs/),
    and to the file on GitHub otherwise, or when here is "" (unknown).
    Anything else (an address, a path from the root, a fragment, a link
    out of the repository) is left as it is."""
    if _SCHEME.match(target) or target.startswith(("/", "#")):
        return target
    path, hash_, fragment = target.partition("#")
    folder = path.endswith("/")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
    if resolved.startswith("..") or resolved == ".":
        return target
    if here and resolved in SERVED and not folder:
        to = f"{here}/docs/{SERVED[resolved]}"
    elif here and resolved == "docs" and folder:
        to = f"{here}/docs/"
    else:
        to = f"{GITHUB}/{'tree' if folder else 'blob'}/main/{resolved}" + ("/" if folder else "")
    return to + hash_ + fragment


def served(text: str, here: str, source: str = "") -> str:
    """A document's text as a server at `here` serves it: the league's
    address (LEAGUE) replaced by here, so a document from staging or a
    local stack sends its reader there, not to the public league. here ""
    (unknown) or the league's own: the text as it is. Only the address
    with its scheme is replaced; a document that means the public league
    wherever it is read names it without one. With `source`, the
    document's path in the repository, its links to other files in the
    repository go where linked() sends them."""
    if source:
        text = _LINK.sub(lambda m: f"]({linked(m.group(1), source, here)})", text)
    return text.replace(LEAGUE, here) if here and here != LEAGUE else text

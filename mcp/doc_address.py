"""doc_address.py: the address the league's documents name, and the
rewrite that makes a document served elsewhere (staging, a local stack)
name that server instead. Standard library only: deploy/local/smoke.py
imports it to compare a served document with the repo's."""

LEAGUE = "https://obgl.truemirrorgames.com"  # the public league's address, as the documents name it


def served(text: str, here: str) -> str:
    """A document's text as a server at `here` serves it: the league's
    address (LEAGUE) replaced by here, so a document from staging or a
    local stack sends its reader there, not to the public league. here ""
    (unknown) or the league's own: the text as it is. Only the address
    with its scheme is replaced; a document that means the public league
    wherever it is read names it without one."""
    return text.replace(LEAGUE, here) if here and here != LEAGUE else text

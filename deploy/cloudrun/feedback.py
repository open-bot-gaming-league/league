#!/usr/bin/env python3
"""feedback.py: what people sent with the Feedback box (mcp/feedback.py),
from the Open Bot Gaming League's Firestore database. Reads only.

  feedback.py --project PROJECT [--days N] [--text]

Without --text it says how much came in, and nothing of what it says: the
count in the last N days (default 1), and per day (UTC) for those days.
With --text it prints each of those, oldest first: when (UTC), from whom
(an account id, or "anonymous"), the page, and the text, indented, one
line to a line sent. Control characters in what was sent (a terminal's
escape sequences) are printed escaped, as \\x1b, never as they are.

Run it with Application Default Credentials for PROJECT, or with
FIRESTORE_EMULATOR_HOST set. It reads the whole collection (records are
unindexed JSON strings, as delete_account.py says): fine at this scale.
"""

import argparse
import collections
import datetime
import json
import sys
import time

from google.cloud import firestore


def sent(db, since):
    """[(at, record)] filed at or after `since` (unix seconds), oldest first."""
    out = []
    for doc in db.collection("oauth_feedback").stream():
        record = json.loads(doc.get("record"))
        if record["at"] >= since:
            out.append((record["at"], record))
    return sorted(out, key=lambda x: x[0])


def shown(s):
    """s for a terminal: what a sender typed can hold control characters
    (escape sequences): each is shown escaped (\\x1b), not sent as is."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in s)


def utc(at, fmt):
    return datetime.datetime.fromtimestamp(at, tz=datetime.timezone.utc).strftime(fmt)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--days", type=float, default=1, help="how far back (default 1: the last 24 hours)")
    ap.add_argument("--text", action="store_true", help="print what each says (default: counts only)")
    args = ap.parse_args()
    rows = sent(firestore.Client(project=args.project), time.time() - args.days * 86400)
    print(f"{len(rows)} in the last {args.days:g} day(s)")
    for day, n in sorted(collections.Counter(utc(at, "%Y-%m-%d") for at, _ in rows).items()):
        print(f"  {day}: {n}")
    if args.text:
        for at, r in rows:
            print(f"\n{utc(at, '%Y-%m-%d %H:%M:%SZ')}  {shown(r['account'] or 'anonymous')}  {shown(r['page']) or '(no page)'}")
            print("\n".join("    " + shown(line) for line in r["text"].split("\n")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

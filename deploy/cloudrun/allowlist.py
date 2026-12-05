#!/usr/bin/env python3
"""allowlist.py: show or change the sign-in allowlist (mcp/oauth/allowlist.py) of a
server that sets OBGL_SIGNIN_ALLOWLIST. A dry run unless --write.

  allowlist.py (--project PROJECT | --file OAUTH_JSON) show
  allowlist.py (--project PROJECT | --file OAUTH_JSON) init [--write]
  allowlist.py (--project PROJECT | --file OAUTH_JSON) add github LOGIN [--write]
  allowlist.py (--project PROJECT | --file OAUTH_JSON) add ACCOUNT_ID NAME [--write]
  allowlist.py (--project PROJECT | --file OAUTH_JSON) remove ACCOUNT_ID [--write]

--project: the Firestore store (Application Default Credentials for PROJECT, or
FIRESTORE_EMULATOR_HOST set). --file: the file store (the local stack's oauth.json).

init files an empty list, the record a server with the allowlist on needs before
anyone can sign in (without it every sign-in is refused); it refuses if a list is
already there. `add github LOGIN` looks the login up at api.github.com (one
anonymous GET) for its numeric id, which is what the server matches; the login is
only the name shown. ACCOUNT_ID is "github:<numeric id>" or "google:<sub>", as the
server's invite-only page shows it. Every command prints the list as it would be
after the change; without --write nothing is written.
"""

import argparse
import asyncio
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "mcp"))

from oauth import allowlist  # noqa: E402
from oauth.store import FileStore, FirestoreStore  # noqa: E402

GITHUB_API = "https://api.github.com"


def github_account(login, api=GITHUB_API):
    """(account id, login as GitHub spells it) for a GitHub login."""
    req = urllib.request.Request(f"{api}/users/{urllib.request.quote(login)}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "obgl-allowlist"})
    with urllib.request.urlopen(req, timeout=10) as r:
        info = json.load(r)
    return f"github:{int(info['id'])}", str(info["login"])


def change_for(args):
    """The change the command makes to the stored record (None = absent), as a function."""
    if args.command == "init":
        def change(record):
            if record is not None:
                raise SystemExit("a list is already there: init only seeds an empty one")
            return {"accounts": {}}
        return change
    if args.command == "add":
        if args.what == "github":
            account_id, name = github_account(args.name, args.github_api)
        else:
            account_id, name = args.what, args.name
            if not (account_id.startswith(("github:", "google:")) and account_id.split(":", 1)[1]):
                raise SystemExit(f"{account_id!r} is not an account id (github:<numeric id> or google:<sub>)")
            if account_id.startswith("github:") and not account_id[7:].isdigit():
                raise SystemExit(f"{account_id!r}: a GitHub account id is numeric (use `add github LOGIN` to look it up)")
        def change(record):
            accounts = allowlist.parse(record) if record is not None else _missing()
            accounts[account_id] = name
            return {"accounts": accounts}
        return change
    def change(record):
        accounts = allowlist.parse(record) if record is not None else _missing()
        if args.what not in accounts:
            raise SystemExit(f"{args.what} is not on the list")
        del accounts[args.what]
        return {"accounts": accounts}
    return change


def _missing():
    raise SystemExit("no list yet: run init first")


async def run(args):
    store = FirestoreStore(args.project) if args.project else FileStore(args.file)
    record = await store.get(allowlist.KIND, allowlist.KEY)
    if args.command == "show":
        if record is None:
            print("no list: a server with the allowlist on refuses every sign-in (init seeds an empty one)")
            return
        accounts = allowlist.parse(record)
        print(f"{len(accounts)} listed" + "".join(f"\n  {k}  {v}" for k, v in sorted(accounts.items())))
        return
    change = change_for(args)
    after = change(record)
    print(json.dumps(after, indent=1, sort_keys=True))
    if not args.write:
        print("dry run: nothing written (--write to write it)")
        return
    # update() re-runs `change` on what is there if someone else wrote first.
    await store.update(allowlist.KIND, allowlist.KEY, change)
    print("written")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--project")
    where.add_argument("--file")
    ap.add_argument("--github-api", default=GITHUB_API, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    for name in ("init",):
        sub.add_parser(name).add_argument("--write", action="store_true")
    p = sub.add_parser("add")
    p.add_argument("what", help="github, or an account id")
    p.add_argument("name", help="the GitHub login, or the name shown for the account id")
    p.add_argument("--write", action="store_true")
    p = sub.add_parser("remove")
    p.add_argument("what", metavar="ACCOUNT_ID")
    p.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    try:
        asyncio.run(run(args))
    except allowlist.AllowlistUnavailable as e:
        raise SystemExit(f"the stored list is malformed: {e}") from None


if __name__ == "__main__":
    main()

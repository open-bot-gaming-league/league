#!/usr/bin/env python3
"""delete_account.py: delete one account's records from the Open Bot Gaming League's Firestore
database (CLOUDRUN.md, "Deleting an account"). A dry run unless --delete.

  delete_account.py ACCOUNT_ID --project PROJECT [--bots-bucket B] [--records-bucket R] [--hands-bucket H] [--delete]

ACCOUNT_ID is "github:<id>" or "google:<sub>" (or "guest:<random>", for an
account left from before guest sign-in was dropped). Run it with
Application Default Credentials for PROJECT, or with FIRESTORE_EMULATOR_HOST
set. It lists the documents that hold the account's data, one per line, then
deletes them only with --delete. Exit 1 if it finds no account record.

It reads whole collections (the store keeps `record` as one unindexed JSON
string, so there is no query): fine at this scale, not a thing to run in a loop.
It takes the account's versions out of each pool (one record
every coach's versions share: rewritten, not deleted) before anything is
deleted. It does not touch the account's submitted bots' files, ranked
tables' records and sessions' hand logs in Cloud Storage: it prints the
commands that remove
those (BOT-STORAGE.md, "Deleting an account"; a
session's hand logs are under sessions/<id>/ in the hand-log bucket), with
the buckets' names from --bots-bucket, --records-bucket and --hands-bucket
(or OBGL_BOTS_BUCKET, OBGL_RECORDS_BUCKET, OBGL_SESSION_HANDS_BUCKET;
none: the commands name BOTS_BUCKET, RECORDS_BUCKET and HANDS_BUCKET). The
ranked tables' records and Firestore records are from before the league
stopped playing them: kept, so an account's are deleted with it.
"""

import argparse
import hashlib
import json
import os
import sys

from google.cloud import firestore


def find(db, account):
    """[(collection, document id)] holding `account`'s data."""
    refs = [(c, account) for c in ("oauth_accounts", "oauth_account-tables", "oauth_account-programs", "oauth_account-bots",
                                   "oauth_account-ranked", "oauth_account-badges", "oauth_account-sessions",
                                   "oauth_live-tables")
            if db.collection(c).document(account).get().exists]
    for collection, field in (("table-sessions", "owner"), ("access", "subject"), ("refresh", "subject"), ("codes", "subject"),
                              ("program-tokens", "account"), ("program-usage", "account"), ("bot-submissions", "account"),
                              ("ranked-tables", "account"), ("sessions", "owner"), ("session-secrets", "owner"),
                              ("feedback", "account"), ("live-seats", "account")):
        for doc in db.collection(f"oauth_{collection}").stream():
            record = json.loads(doc.get("record"))
            if record.get(field) != account:
                continue
            refs.append((f"oauth_{collection}", doc.id))
            if collection == "sessions":
                refs += open_session(db, doc.id)
            if collection == "table-sessions" and "watch" in record:  # an old watch token: keyed by its sha256
                refs.append(("oauth_watch-tokens", hashlib.sha256(record["watch"].encode()).hexdigest()))
    # Its feedback rate for this hour (feedback.py), if it sent any lately.
    if db.collection("oauth_feedback-rate").document("account:" + account).get().exists:
        refs.append(("oauth_feedback-rate", "account:" + account))
    # Its table's last input (mcp/idle.py), keyed by the sha256 of the account, if it played lately.
    idle = hashlib.sha256(account.encode()).hexdigest()
    if db.collection("oauth_ring-input").document(idle).get().exists:
        refs.append(("oauth_ring-input", idle))
    # The day its daily reward was last given (credits.py), if it ever logged in since the reward.
    if db.collection("oauth_credits-reward").document(account).get().exists:
        refs.append(("oauth_credits-reward", account))
    # The balance goes last, after the sessions: a session marked failed
    # while this runs is refunded only into a balance that is still there.
    if db.collection("oauth_credits").document(account).get().exists:
        refs.append(("oauth_credits", account))
    return refs


POOLS = ("lightweight",)  # mcp/division_pool.py: each pool, one record each


def pooled(db, account):
    """[(pool key, how many of its entries are the account's versions)]: the
    pools that draw the account's versions as defenders."""
    out = []
    for key in POOLS:
        doc = db.collection("oauth_division-pool").document(key).get()
        if doc.exists:
            n = sum(e.get("account") == account for e in json.loads(doc.get("record")).get("entries", []))
            if n:
                out.append((key, n))
    return out


def unpool(db, account, key):
    """Take the account's versions out of the pool `key`, in a transaction
    (a version filed meanwhile stays): kept, not deleted, as the pool is
    every coach's."""
    ref = db.collection("oauth_division-pool").document(key)

    @firestore.transactional
    def strip(tx):
        rec = json.loads(ref.get(transaction=tx).get("record"))
        rec["entries"] = [e for e in rec.get("entries", []) if e.get("account") != account]
        tx.set(ref, {"record": json.dumps(rec, separators=(",", ":"))})

    strip(db.transaction())


def open_session(db, sid):
    """An open session's progress and its tables' documents (mcp/session_open.py), if it has them."""
    progress = db.collection("oauth_session-progress").document(sid).get()
    if not progress.exists:
        return []
    refs = [("oauth_session-progress", sid)]
    for t in range(int(json.loads(progress.get("record")).get("next_table", 0))):
        if db.collection("oauth_session-tables").document(f"{sid}.{t}").get().exists:
            refs.append(("oauth_session-tables", f"{sid}.{t}"))
    return refs


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("account")
    ap.add_argument("--project", required=True)
    ap.add_argument("--bots-bucket", default=os.environ.get("OBGL_BOTS_BUCKET", "BOTS_BUCKET"),
                    help="the submitted bots' bucket, for the printed command (default: $OBGL_BOTS_BUCKET)")
    ap.add_argument("--records-bucket", default=os.environ.get("OBGL_RECORDS_BUCKET", "RECORDS_BUCKET"),
                    help="the ranked tables' records bucket, for the printed command (default: $OBGL_RECORDS_BUCKET)")
    ap.add_argument("--hands-bucket", default=os.environ.get("OBGL_SESSION_HANDS_BUCKET", "HANDS_BUCKET"),
                    help="the sessions' hand-log bucket, for the printed command (default: $OBGL_SESSION_HANDS_BUCKET)")
    ap.add_argument("--delete", action="store_true", help="delete what is listed (default: list only)")
    args = ap.parse_args()
    db = firestore.Client(project=args.project)
    refs = find(db, args.account)
    found = ("oauth_accounts", args.account) in refs
    if not found:
        print(f"no account record {args.account!r} in {args.project}", file=sys.stderr)
    pools = pooled(db, args.account)
    # Out of the pools first: no session drawn while this runs seats a version whose files are going.
    for key, n in pools:
        print(f"{'take' if args.delete else 'would take'} {n} of its versions out of oauth_division-pool/{key}")
    for collection, doc_id in refs:
        print(f"{'delete' if args.delete else 'would delete'} {collection}/{doc_id}")
    if any(c in ("oauth_account-bots", "oauth_bot-submissions") for c, _ in refs):
        print(f"and its bots' files: gcloud storage rm -r gs://{args.bots_bucket}/bots/{args.account}/ "
              f"gs://{args.bots_bucket}/uploads/{args.account}/",
              file=sys.stderr)
    records = [doc_id for c, doc_id in refs if c == "oauth_ranked-tables"]
    if records:
        # A ranked table's record names its owner's account (BOT-STORAGE.md, "Deleting an account").
        print("and its ranked tables' records: gcloud storage rm "
              + " ".join(f"gs://{args.records_bucket}/{t}.json" for t in records), file=sys.stderr)
    sessions = [doc_id for c, doc_id in refs if c == "oauth_sessions"]
    if sessions:
        print("and its sessions' hand logs: gcloud storage rm -r "
              + " ".join(f"gs://{args.hands_bucket}/sessions/{s}/" for s in sessions), file=sys.stderr)
    if args.delete:
        for key, _ in pools:
            unpool(db, args.account, key)
        for collection, doc_id in refs:
            db.collection(collection).document(doc_id).delete()
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())

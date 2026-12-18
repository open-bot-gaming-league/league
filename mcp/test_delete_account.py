"""deploy/cloudrun/delete_account.py against the Firestore emulator: it lists
what holds one account's data (dry run), deletes exactly that with --delete,
and leaves every other account's records alone. Skips without
FIRESTORE_EMULATOR_HOST (the Firestore tests' emulator; see test_oauth_store.py).
"""

import hashlib
import json
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import idle
from feedback import Feedback
from idle import Idle
from live_tables import LiveTables, seat_key
from test_live_tables import snap
from oauth.store import FirestoreStore
from programs import ProgramTokens

# The heads-up table's account list held an account's latest 20 sessions
# (tables.py, gone): a deleted account may still have one that long.
LIST_LIMIT = 20

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "cloudrun", "delete_account.py")
ME, OTHER = "github:1", "github:2"
FAR = 4_000_000_000


def _run(project, *args):
    env = {k: v for k, v in os.environ.items() if k not in ("OBGL_BOTS_BUCKET", "OBGL_SESSION_HANDS_BUCKET")}
    env["GOOGLE_CLOUD_PROJECT"] = project
    return subprocess.run([sys.executable, SCRIPT, "--project", project, *args], capture_output=True, text=True, env=env, timeout=60)


async def _populate(store, account, sessions, old_sessions=0):
    """What a signed-in account leaves behind: the account, its table
    sessions (the newest is its table; `old_sessions` more from before one
    table per login, each with a watch token), an access and a refresh
    token, and its program token, used."""
    await store.put("accounts", account, {"provider": "github", "provider_user_id": account[7:], "display_name": "n"})
    ids = [f"{account}-s{n}" for n in range(sessions + old_sessions)]
    for n, session_id in enumerate(ids):
        record = {"owner": account, "created_at": 1}
        if n < old_sessions:
            record["watch"] = f"watch-{session_id}"
            await store.put("watch-tokens", hashlib.sha256(record["watch"].encode()).hexdigest(), {"session": session_id})
        await store.put("table-sessions", session_id, record)
    await store.put("account-tables", account, {"sessions": list(reversed(ids))[:LIST_LIMIT]})
    for kind in ("access", "refresh"):
        await store.put(kind, hashlib.sha256(f"{kind}-{account}".encode()).hexdigest(), {"subject": account, "expires_at": FAR})
    await store.put("account-bots", account, {"versions": [], "open": f"{account}-bot"})
    await store.put("bot-submissions", f"{account}-bot", {"account": account, "state": "open"})
    await store.put("account-ranked", account, {"tables": [f"{account}-table"]})
    await store.put("ranked-tables", f"{account}-table", {"account": account, "state": "done"})
    await store.put("account-badges", account, {"badges": [{"badge": "win", "table": f"{account}-table"}]})
    await store.put("account-sessions", account, {"ids": [f"{account}-run"]})
    await store.put("credits", account, {"balance": 700, "day": "2026-12-06"})
    await store.put("credits-reward", account, {"rewarded": "2026-12-06"})
    await store.put("sessions", f"{account}-run", {"owner": account, "state": "queued", "plan": {}, "plan_sha": "0" * 64})
    await store.put("session-secrets", f"{account}-run", {"owner": account, "secret": "s", "plan_sha": "0" * 64})
    # An open session's progress and its tables (table 1 never filed).
    await store.put("session-progress", f"{account}-run", {"next_table": 3, "launches": []})
    for t in (0, 2):
        await store.put("session-tables", f"{account}-run.{t}", {"claim": "e/0", "record": None})
    await Idle(store).input(account, True)  # its table's last input
    await Feedback(store).send(f"from {account}", "https://x/", account, "1.2.3.4")  # its feedback and its rate this hour
    await Feedback(store).send("anonymous", "https://x/", None, "1.2.3.4")  # no one's: never listed
    # Its table at the six-seat table, kept, with a seat code given to an AI (live_tables.py).
    table = hashlib.sha256(account.encode()).hexdigest()[:16]
    await LiveTables(store).save(account, snap(owner=account, table=table, codes=[f"seat_{table}"]), new=True, cookie=None)
    # Two versions' leaderboard records (boards.py), one of a version deleted since (not in its bot list).
    for bot, version in (("mybot", 1), ("gone", 3)):
        key = f"{account}~{bot}~{version}"
        await store.put("board-log", key, {"sessions": 1, "entries": []})
        await store.put("board", key, {"account": account, "bot": bot, "version": version, "sessions": 1, "hands": 100,
                                       "net": 0, "n": 0, "sum": 0, "sumsq": "0", "tables": 1, "points": 1.0, "points_q": "1", "updated": 1.0})
    programs = ProgramTokens(store)
    used = await programs.create(account, "one")
    assert await programs.check(used["token"]) is not None  # writes its program-usage record
    return used["token"]


@pytest.mark.asyncio
async def test_dry_run_lists_then_delete_removes_only_that_account():
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    import boards
    project = f"demo-obgl-{uuid.uuid4().hex[:12]}"
    store = FirestoreStore(project)
    new, old = LIST_LIMIT, 2  # past the 20 sessions an account's list remembers: the script must still find them
    my_token = await _populate(store, ME, new, old)
    other_token = await _populate(store, OTHER, 2)
    ten = "github:10"  # an account id ME's is the start of: none of its records is ME's
    await store.put("board", f"{ten}~x~1", {"account": ten, "bot": "x", "version": 1, "sessions": 1, "hands": 10, "net": 0,
                                           "n": 0, "sum": 0, "sumsq": "0", "tables": 1, "points": 0.0, "points_q": "0", "updated": 1.0})
    await store.put("board-log", f"{ten}~x~1", {"sessions": 1, "entries": []})
    labels = lambda got: sorted(r["label"] for r in got["standings"])  # noqa: E731
    assert labels(await boards.Standings(store).board("bb100")) == ["gone v3", "gone v3", "mybot v1", "mybot v1", "x v1"]

    dry = _run(project, ME)
    assert dry.returncode == 0, dry.stderr
    listed = dry.stdout.splitlines()
    # account + its list + its program list, each session (+ an old one's watch token),
    # access + refresh, the program token + its usage record, its bot list + a submission,
    # its ranked tables' list + a table, its badges, its sessions' list + a session's index and secret,
    # its feedback + its feedback rate, its reward day + its credits, its open session's progress + two tables,
    # its live table + its one seat code, its table's last input, its two versions' board logs and standings
    assert len(listed) == 3 + (new + old) + old + 2 + 1 + 1 + 2 + 2 + 1 + 3 + 2 + 2 + 3 + 2 + 1 + 4, listed
    assert all(line.startswith("would delete oauth_") for line in listed) and not any("github:2" in line for line in listed)
    assert listed[-1] == f"would delete oauth_credits/{ME}"  # last: after the sessions (a refund needs the balance there)
    assert await store.get("accounts", ME) is not None  # a dry run deletes nothing

    assert "gs://BOTS_BUCKET/bots/github:1/" in dry.stderr and "gs://HANDS_BUCKET/sessions/github:1-run/" in dry.stderr  # no bucket named: the command says where it goes
    done = _run(project, ME, "--delete", "--bots-bucket", "the-bots", "--hands-bucket", "the-hands")
    assert done.returncode == 0, done.stderr
    assert await store.get("accounts", ME) is None
    assert await store.get("account-tables", ME) is None
    assert await store.get("account-programs", ME) is None
    assert await store.get("account-bots", ME) is None and await store.get("bot-submissions", f"{ME}-bot") is None
    assert "gs://the-bots/bots/github:1/" in done.stderr and "gs://the-bots/uploads/github:1/" in done.stderr
    assert f"{ME}-table.json" not in done.stderr  # the ranked tables' records bucket is gone: no command for it
    assert await store.get("ranked-tables", f"{ME}-table") is None and await store.get("account-ranked", ME) is None
    assert await store.get("account-badges", ME) is None
    assert f"gs://the-hands/sessions/{ME}-run/" in done.stderr and f"{OTHER}-run" not in done.stderr
    for kind, key in (("account-sessions", ME), ("sessions", f"{ME}-run"), ("session-secrets", f"{ME}-run"), ("credits", ME), ("credits-reward", ME),
                      ("session-progress", f"{ME}-run"), ("session-tables", f"{ME}-run.0"), ("session-tables", f"{ME}-run.2")):
        assert await store.get(kind, key) is None, kind
    assert await store.get("table-sessions", f"{ME}-s0") is None
    assert await store.get("feedback-rate", f"account:{ME}") is None
    assert await store.get(idle.KIND, hashlib.sha256(ME.encode()).hexdigest()) is None
    assert await store.get(idle.KIND, hashlib.sha256(OTHER.encode()).hexdigest()) is not None
    me_table, other_table = (hashlib.sha256(a.encode()).hexdigest()[:16] for a in (ME, OTHER))
    assert await store.get("live-tables", ME) is None and await store.get("live-seats", seat_key(f"seat_{me_table}")) is None
    assert await store.get("live-tables", OTHER) is not None
    assert await store.get("live-seats", seat_key(f"seat_{other_table}")) is not None
    left = [json.loads(d.get("record")) async for d in store._db().collection("oauth_feedback").stream()]
    assert sorted(r["text"] for r in left) == ["anonymous", "anonymous", f"from {OTHER}"]  # the other account's, and no one's
    assert await store.get("table-sessions", f"{ME}-s{new + old - 1}") is None
    assert await store.get("watch-tokens", hashlib.sha256(f"watch-{ME}-s0".encode()).hexdigest()) is None
    for kind in ("access", "refresh"):
        assert await store.get(kind, hashlib.sha256(f"{kind}-{ME}".encode()).hexdigest()) is None
    assert await ProgramTokens(store).check(my_token) is None
    # The other account is whole.
    assert await store.get("accounts", OTHER) is not None
    assert len((await store.get("account-tables", OTHER))["sessions"]) == 2
    assert await store.get("access", hashlib.sha256(f"access-{OTHER}".encode()).hexdigest()) is not None
    assert await ProgramTokens(store).check(other_token) is not None
    assert (await ProgramTokens(store).get(OTHER))["label"] == "one"
    assert await store.get("bot-submissions", f"{OTHER}-bot") is not None
    assert await store.get("ranked-tables", f"{OTHER}-table") is not None
    assert await store.get("account-badges", OTHER) is not None
    assert await store.get("sessions", f"{OTHER}-run") is not None and await store.get("session-secrets", f"{OTHER}-run") is not None
    assert await store.get("session-tables", f"{OTHER}-run.2") is not None
    assert await store.get("credits", OTHER) is not None

    # Its versions' board records are gone, and so are its rows on the boards; the others' stay.
    for kind in ("board", "board-log"):
        assert await store.get(kind, f"{ME}~mybot~1") is None and await store.get(kind, f"{ME}~gone~3") is None, kind
        assert await store.get(kind, f"{OTHER}~mybot~1") is not None and await store.get(kind, f"{ten}~x~1") is not None, kind
    after = await boards.Standings(store).board("bb100")
    assert labels(after) == ["gone v3", "mybot v1", "x v1"] and ME not in json.dumps(after)

    again = _run(project, ME)
    assert again.returncode == 1 and "no account record" in again.stderr


@pytest.mark.asyncio
async def test_an_accounts_versions_leave_the_division_pool_and_others_stay():
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    import division_pool
    project = f"demo-obgl-{uuid.uuid4().hex[:12]}"
    store = FirestoreStore(project)
    await store.put("accounts", ME, {"provider": "github", "provider_user_id": "1", "display_name": "n"})
    pool = {"entries": [{"account": a, "name": "b", "version": v, "created_at": FAR} for a, v in ((ME, 1), (OTHER, 1), (ME, 2))]}
    await store.put(*division_pool.KEY, pool)
    dry = _run(project, ME)
    assert dry.returncode == 0, dry.stderr
    assert dry.stdout.splitlines()[0] == "would take 2 of its versions out of oauth_division-pool/lightweight", dry.stdout
    assert await store.get(*division_pool.KEY) == pool  # a dry run changes nothing
    done = _run(project, ME, "--delete")
    assert done.returncode == 0, done.stderr
    assert await store.get(*division_pool.KEY) == {"entries": [{"account": OTHER, "name": "b", "version": 1, "created_at": FAR}]}

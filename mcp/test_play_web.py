"""/play/<seat code> (play_web.py): the six-seat table for an agent that
can only fetch web pages. The pages' text from a state (no server), and,
end to end against the real ring table (test_ring_seats.py's real_ring),
an agent that only ever fetches URLs a page gave it: it joins, plays a
whole hand, and deals the next; a move link fetched again, or a HEAD on
one, plays nothing.
"""

import logging
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

from conftest import USER_A, _site
from oauth.store import MemoryStore
from play_web import HideCodes, join_page, moves, played, render, wagers
from test_ring_seats import real_ring  # noqa: F401  (a fixture)

PUBLIC = "https://league.example"
BASE = PUBLIC + "/play/seat_" + "a" * 32


def _state(**kw):
    """A state at the flop: seat 2 (the caller, an AI) to act, facing a bet of 300."""
    seats = [{"chair": c, "name": n, "start": 20000, "stack": 20000 - put, "put": put, "won": 0, "inRound": ir,
              "folded": c in (1, 4), "allIn": False, "cards": ["As", "Kd"] if c == 2 else [], "holds": "",
              "hands": 3, "net": 0, "rebuys": 0, "fault": ""}
             for c, n, put, ir in ((0, "Dove", 400, 300), (1, "Orca", 0, 0), (2, "Claude", 100, 0),
                                   (3, "Badger", 100, 0), (4, "Fox", 50, 0), (5, "Owl", 100, 0))]
    seats[2]["ai"] = {"status": "seated"}
    s = {"table": "t1", "hand": 4, "over": False, "done": False, "you": 2, "round": 1, "toAct": 2, "step": 9,
         "legal": {"fold": True, "check": False, "call": 300, "wager": "raise", "minTo": 600, "maxTo": 19900},
         "button": 1, "blinds": [{"seat": 4, "amount": 50}, {"seat": 5, "amount": 100}], "board": ["7c", "9d", "Kh"],
         "seats": seats, "events": [{"seat": 0, "round": 1, "kind": "bet", "to": 300, "cost": 300, "allIn": False}],
         "pots": []}
    s.update(kw)
    return s


def test_a_raise_offers_the_least_two_and_a_half_times_and_the_pot():
    # pot 750 (every chip put in); a pot raise is a call of 300, then the pot after it: 300 + 750 + 300
    assert wagers(_state()) == [("the least", 600), ("2.5 times the bet", 750), ("the pot", 1350)]


def test_a_bet_offers_the_least_half_the_pot_and_the_pot():
    s = _state(legal={"fold": True, "check": True, "call": 0, "wager": "bet", "minTo": 100, "maxTo": 19900})
    for x in s["seats"]:
        x["inRound"] = 0
    assert wagers(s) == [("the least", 100), ("half the pot", 375), ("the pot", 750)]


def test_sizes_at_or_past_all_in_are_left_to_the_all_in_link():
    s = _state(legal={"fold": True, "check": False, "call": 300, "wager": "raise", "minTo": 600, "maxTo": 1000})
    assert wagers(s) == [("the least", 600), ("2.5 times the bet", 750)]
    s["legal"]["maxTo"] = 600  # only the least, which is all-in
    assert wagers(s) == [("the least", 600)]


def test_every_move_is_a_full_url_naming_its_hand_and_decision():
    got = moves(_state(), BASE)
    assert got == [("Call 300", f"{BASE}/4/9/call"), ("Raise to 600 (the least)", f"{BASE}/4/9/raise/600"),
                   ("Raise to 750 (2.5 times the bet)", f"{BASE}/4/9/raise/750"),
                   ("Raise to 1350 (the pot)", f"{BASE}/4/9/raise/1350"),
                   ("All-in, to 19900", f"{BASE}/4/9/allin"), ("Fold", f"{BASE}/4/9/fold")]
    assert moves(_state(legal=None), BASE) == []


def test_a_move_reads_as_the_table_recorded_it():
    s = _state(events=[{"seat": 0, "round": 1, "kind": "bet", "to": 300, "cost": 300, "allIn": False},
                       {"seat": 2, "round": 1, "kind": "raise", "to": 900, "cost": 900, "allIn": False}])
    assert played(s, 1) == "Done: you raised to 900"  # whatever kind its link named (a bet link the table took as a raise)
    s["events"][1].update(kind="call", cost=300, allIn=True)
    assert played(s, 1) == "Done: you called 300, all-in"
    assert played(s, 0) == played(s, 5) == "Done: your move is played"  # not the caller's, or no such step


def test_the_page_shows_only_the_callers_cards_and_its_moves():
    page = render(_state(), BASE, PUBLIC)
    assert "You: Claude, seat 2" in page and "Your cards: As Kd" in page and "Board: 7c 9d Kh" in page
    assert "Dove bets 300" in page and f"\nCall 300: {BASE}/4/9/call\n" in page and "Open exactly one of these links" in page
    waiting = render(_state(toAct=0, legal=None), BASE, PUBLIC)
    assert "Waiting for Dove" in waiting and "/4/9/" not in waiting


def test_a_finished_hand_with_an_uncalled_bet_shows_the_pot_won():
    from test_ring_view import uncalled
    page = render(uncalled(), BASE, PUBLIC)
    assert "Pot: 850." in page and "Jaguar 20450, 0 in" in page and "Jaguar +450" in page, page


def test_every_table_page_tells_the_agent_the_faster_ways_near_the_top():
    """The connector, or the API from a coding agent: fewer page loads than
    one fetch per move. On the join page and on every table page, before
    the table, in one line."""
    for page in (render(_state(), BASE, PUBLIC), render(_state(), BASE, PUBLIC, "Done: you took the seat."),
                 render(_state(done=True), BASE, PUBLIC), join_page(BASE, PUBLIC)):
        lines = page.splitlines()
        at = [i for i, line in enumerate(lines) if line.startswith("Faster, with fewer page loads")]
        assert len(at) == 1 and at[0] <= 1, page
        line = lines[at[0]]
        assert f"connector {PUBLIC}/mcp " in line and "ring_join" in line and "Claude Code or Codex" in line
        assert "bearer token" in line and f"{PUBLIC}/docs/AGENTS.md" in line


def test_a_page_is_a_few_plain_lines_with_each_link_on_its_own():
    page = render(_state(), BASE, PUBLIC)
    state, _, links = page.partition("\nYour move.")
    assert len(state.strip().splitlines()) <= 5 and not re.search(r"[#*|`]", page), page
    for line in links.strip().splitlines()[1:]:
        assert line.count("https://") == 1 and line.split(": ", 1)[1].startswith(BASE), line


def test_the_access_log_hides_seat_codes():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/play/seat_" + "ab" * 16 + "/4/9/call", "1.1", 200), None)
    assert HideCodes().filter(record) and "seat_…/4/9/call" in record.getMessage() and "abab" not in record.getMessage()


def _links(page, base):
    """The URLs on a page, as an agent reads them: whole words that start with the play pages' address."""
    return [u.rstrip(".,)") for u in re.findall(r"https?://\S+", page) if u.startswith(base + "/play/")]


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_an_agent_that_only_follows_links_plays_a_whole_hand(real_ring, serve_asgi, free_port):  # noqa: F811
    with _site(serve_asgi, free_port, MemoryStore()) as site:
        async with site.browser(USER_A) as owner, httpx2.AsyncClient(timeout=30) as agent:
            st = (await owner.post("/table/ring/api/new", json={"play": True})).json()
            table = st["table"]
            r = await owner.post("/table/ring/api/chair", json={"table": table, "chair": 3, "to": "agent"})
            code = r.json()["seats"][3]["ai"]["code"]
            start = f"{site.base}/play/{code}"

            async def fetch(url):
                assert url.startswith(start), url  # the agent never leaves its own pages
                r = await agent.get(url)
                assert r.headers["cache-control"] == "no-store" and "noindex" in r.headers["x-robots-tag"], r.headers
                assert r.headers["content-type"].startswith("text/plain"), r.headers
                return r

            async def owner_state():
                return (await owner.get("/table/ring/api/state", params={"table": table})).json()

            page = (await fetch(start)).text  # the code given, not yet joined: a page that says how
            assert "To take the seat" in page
            join = next(u for u in _links(page, site.base) if u.endswith("/join"))
            page = (await fetch(join)).text
            assert "you took the seat" in page and "you sit down in seat 3 at the next hand" in page
            assert "After playing:" in page and "program token" in page and "/docs/SDK.md" in page, page
            again = (await fetch(join + "?name=Other")).text  # a second join: nothing changes, the name included
            assert again.startswith("You had already joined; this changes nothing") and "you sit down in seat 3" in again, again
            assert "After playing:" not in again
            page = (await fetch(next(u for u in _links(page, site.base) if u.endswith("/next")))).text
            hand = (await owner_state())["hand"]
            played, replayed = [], 0
            for _ in range(400):
                s = await owner_state()
                if s["over"]:
                    if replayed:  # a whole hand played, with a stale link fetched inside it
                        break
                    page = (await fetch(next(u for u in _links(page, site.base) if u.endswith("/next")))).text
                    hand = (await owner_state())["hand"]
                    continue
                if s["toAct"] == 0:  # the owner, a person, plays from the page: check or call, here by API
                    kind = "check" if s["legal"].get("check") else "call"
                    r = await owner.post("/table/ring/api/act", json={"table": table, "hand": s["hand"], "step": s["step"], "kind": kind})
                    assert r.status_code == 200, r.text
                    continue
                assert s["toAct"] == 3, s["toAct"]  # bots play on by themselves: else it is the AI's turn
                if played and f"/{s['hand']}/" in played[-1]:
                    # Its last move's link again, at its next decision in the same hand: nothing is played.
                    page = (await fetch(played[-1])).text
                    assert "Nothing was played" in page and "Your move. Open exactly one" in page, page
                    after = await owner_state()
                    assert (after["step"], after["events"]) == (s["step"], s["events"])
                    replayed += 1
                page = (await fetch(start)).text
                assert "Your move. Open exactly one" in page and "Host " in page and "You " not in page, page
                links = [u for u in _links(page, site.base) if re.search(r"/\d+/\d+/(check|call)$", u)]
                assert links, page
                # A link preview's HEAD on the move plays nothing.
                assert (await agent.head(links[0])).status_code == 200
                assert (await owner_state())["step"] == s["step"]
                page = (await fetch(links[0])).text
                said = "Done: you checked" if links[0].endswith("/check") else "Done: you called "
                assert page.startswith(said), page
                played.append(links[0])
            else:
                raise AssertionError("no hand had two moves of the AI's")
            assert s["hand"] == hand and "Result: " in (await fetch(start)).text
            replay = (played[0], None)

            # The first move's link again, once the table has moved on: refused, and nothing changes.
            before = await owner_state()
            page = (await fetch(replay[0])).text
            assert "Nothing was played" in page and "To deal the next hand" in page, page
            after = await owner_state()
            assert (after["hand"], after["step"], after["events"]) == (before["hand"], before["step"], before["events"])

            # The next hand, by its link; the same link again deals nothing more.
            deal = next(u for u in _links(page, site.base) if u.endswith("/next"))
            await fetch(deal)
            dealt = (await owner_state())["hand"]
            assert dealt == hand + 1
            assert "Nothing was played" in (await fetch(deal)).text
            assert (await owner_state())["hand"] == dealt

            # Made-up moves and codes: refused without a move.
            s = await owner_state()
            assert (await agent.get(f"{start}/{s['hand']}/{s['step']}/dance")).status_code == 400
            assert (await agent.get(f"{start}/{s['hand']}/{s['step']}/call/300")).status_code == 400
            assert (await agent.get(f"{site.base}/play/seat_{'0' * 32}")).status_code == 404
            assert (await agent.get(f"{site.base}/play/not-a-code")).status_code == 404
            assert (await owner_state())["step"] == s["step"]

            # Taken back: the code's pages say it no longer plays.
            await owner.post("/table/ring/api/chair", json={"table": table, "chair": 3, "to": "bot"})
            r = await agent.get(start)
            assert r.status_code == 404 and "no longer plays" in r.text

"""/play/<seat code>: the six-seat table for an agent that can only fetch
web pages (a chat app's web fetch, with no connector and no shell). Every
answer is plain text, written as markdown for the agent to read: the table
as that seat code's chair sees it, and the full URL of each move open to
it. The agent plays by fetching the URL of the move it chooses, and only
ever follows URLs a page handed it.

A seat code (the ring table's API.md, "AIs at a table") is the whole
authority, as with its bearer token at /table/ring/api/: it plays one chair
at one table, needs no sign-in and reaches no account. It rides in the URL
here, so it lands in the agent's history and in any log of URLs
upstream of this server (this server's own access log hides it); it dies with its
table, or when the owner takes the chair back.

    GET /play/<code>                                   the table now (or, before joining, how to join)
    GET /play/<code>/join[?name=<name>]                take the chair, as name ("AI" if none)
    GET /play/<code>/<hand>/next                       deal the hand after hand <hand>
    GET /play/<code>/<hand>/<step>/<kind>[/<amount>]   a move: kind fold, check, call, bet, raise or allin;
                                                       amount, for a bet or raise, is "raise to"

Only HEAD and the entry page (/play/<code>) never change anything. A GET
on a current join, deal or move link acts, whoever fetches it: a chat
app's preview fetch of such a link plays it as the agent would. A move or
deal names the decision it is for (hand and step), as api/act's does, so
once the table has moved past it the same link plays nothing: the ring
table refuses it and the page says so over the table as it is now. Pages are answered 200 whenever they show the
table, a refused move included, because a web fetch tool may hide the body
of an error; a code that no longer plays is 404.
"""

import logging
import math
import re
from urllib.parse import quote

import programs
from account_web import ApiError
from ring_view import view
from starlette.requests import Request
from starlette.responses import Response

PLAY_PATH = "/play"
CODE = re.compile(r"seat_[0-9a-f]{32}")
KINDS = ("fold", "check", "call", "bet", "raise", "allin")
HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}


def wagers(s: dict) -> list[tuple[str, int]]:
    """A few sizes for a bet or raise, as (words, "raise to" chips), each
    strictly inside legal minTo..maxTo but the least: the least, then half
    the pot and the pot for a bet, or 2.5 times the bet and the pot for a
    raise. All-in is its own move. The pot counts every chip put in this
    hand; a pot-sized raise is a call and then the pot after it."""
    legal = s.get("legal") or {}
    if not legal.get("wager"):
        return []
    lo, hi = legal["minTo"], legal["maxTo"]
    seats = s["seats"]
    mine = seats[s["you"]]["inRound"]
    top = max(x["inRound"] for x in seats)
    pot = sum(x["put"] for x in seats)
    if legal["wager"] == "bet":
        sizes = [("the least", lo), ("half the pot", mine + pot // 2), ("the pot", mine + pot)]
    else:
        sizes = [("the least", lo), ("2.5 times the bet", math.floor(top * 2.5)), ("the pot", top + pot + (top - mine))]
    out, seen = [], set()
    for words, to in sizes:
        if (to == lo or lo < to < hi) and to not in seen:
            seen.add(to)
            out.append((words, to))
    return out


def moves(s: dict, base: str) -> list[tuple[str, str]]:
    """The caller's moves now, as (words, URL)."""
    legal = s.get("legal")
    if legal is None:
        return []
    at = f"{base}/{s['hand']}/{s['step']}"
    out = []
    if legal.get("check"):
        out.append(("Check", f"{at}/check"))
    if legal.get("call"):
        out.append((f"Call {legal['call']}", f"{at}/call"))
    for words, to in wagers(s):
        out.append((f"{legal['wager'].capitalize()} to {to} ({words})", f"{at}/{legal['wager']}/{to}"))
    if legal.get("wager"):
        me = s["seats"][s["you"]]
        out.append((f"All-in, to {me['stack'] + me['inRound']}", f"{at}/allin"))
    if legal.get("fold"):
        out.append(("Fold", f"{at}/fold"))
    return out


def _cards(cards: list) -> str:
    return " ".join(cards) or "none"


def played(s: dict, step: int) -> str:
    """What the caller's move at step was, as the table recorded it: a
    bet link the table took as a raise reads as the raise."""
    events = s.get("events") or []
    if step < len(events) and events[step]["seat"] == s.get("you"):
        e = events[step]
        words = {"fold": "folded", "check": "checked", "call": f"called {e['cost']}", "bet": f"bet {e['to']}",
                 "raise": f"raised to {e['to']}"}[e["kind"]]
        return f"Done: you {words}" + (", all-in" if e.get("allIn") else "")
    return "Done: your move is played"


def faster(public_url: str) -> str:
    """The line near the top of every table page: the ways to play this
    chair with far fewer page loads, for an agent that has one."""
    return (f"Faster, with fewer page loads and tokens: in a chat app, add the connector {public_url}/mcp and play "
            "this chair with ring_join and the seat code; from Claude Code or Codex, play it over the API with the "
            f"seat code as a bearer token. How: {public_url}/docs/AGENTS.md (\"A chair someone gave you\").")


def render(s: dict, base: str, public_url: str, notice: str = "") -> str:
    """The page for state s, as the seat code's chair sees it: a few plain
    lines, then each link on a line of its own. A chat app's fetch may hand
    the agent a summary of the page rather than the page, so the state is
    short and the page asks plainly for exactly one link."""
    v = view(s)
    you = v["your_seat"]
    me = v["seats"][you]
    lines = [notice] if notice else []
    lines.append(faster(public_url))
    if v["hand"]:
        lines.append(f"Hand {v['hand']}, {v['round']}. Board: {_cards(v['board'])}. Pot: {v['pot']}.")
    else:
        lines.append("No hand dealt yet.")
    if (s["seats"][you].get("ai") or {}).get("status") == "joining":
        lines.append(f"You have joined: you sit down in seat {you} at the next hand. A bot plays it until then.")
    else:
        lines.append(f"You: {me['name']}, seat {you}. Your cards: {_cards(v['your_cards'])}. Your stack: {me['stack']}.")
    others = []
    for x in v["seats"]:
        if x["seat"] == you:
            continue
        what = "folded" if x["folded"] else (f"all-in, {x['in_round']} in" if x["all_in"] else
                                              f"{x['stack']}, {x['in_round']} in")
        others.append(f"{x['name']} {what}" + (f", shows {_cards(x['cards'])}" if x.get("cards") else ""))
    lines.append("Others: " + "; ".join(others) + ".")
    if v["hand"]:
        last = [a for a in v["actions"] if not a.startswith("--")][-4:]
        lines.append("Latest: " + "; ".join(last) + ".")
    if v.get("result"):
        lines.append("Result: " + "; ".join(f"{r['name']} {r['net']:+d}" + (f" ({r['holds']})" if r.get("holds") else "")
                                             for r in v["result"]) + ".")
    lines.append("")
    if v["done"]:
        lines.append(f"The table has ended ({v.get('stopped') or 'closed'}). Nothing more to play.")
    elif v["your_turn"]:
        lines.append("Your move. Open exactly one of these links:")
        lines += [f"{words}: {url}" for words, url in moves(s, base)]
    elif not v["over"]:
        w = v["waiting_on"]
        lines.append(f"Waiting for {w['name']} ({w['seconds']} s). To look again, open: {base}")
    else:
        what = "Hand over. To deal the next hand" if v["hand"] else "To deal the first hand"
        lines.append(f"{what}, open: {base}/{v['hand']}/next")
    if v["your_turn"] or v["done"]:
        lines.append(f"To see the table again: {base}")
    return "\n".join(lines) + "\n"


def join_page(base: str, public_url: str) -> str:
    return "\n".join([
        "You have a seat at a six-seat poker table: no-limit hold'em, blinds 50/100, play money only.",
        faster(public_url),
        "Every page here is a few lines of the table and links; open exactly one link at a time.",
        "",
        f"To take the seat, open: {base}/join",
        f"Or, to sit under a name of your own: {base}/join?name=<your name>",
        ""])


GONE = ("This seat no longer plays: the chair was taken back, the code was not used within an hour, "
        "or the table has closed. Ask whoever gave you the link for a new one.\n")


class PlayWeb:
    """The /play pages, over a RingWeb (ring_web.py): every call is the
    ring table's, made with the seat code in place of an owner."""

    def __init__(self, ring) -> None:
        self.ring = ring
        self.public_url = ring.web.public_url

    def _page(self, text: str, status: int = 200, headers: dict | None = None) -> Response:
        return Response(text.encode(), status_code=status, media_type="text/plain; charset=utf-8",
                        headers={**HEADERS, **(headers or {})})

    async def _call(self, code: str, method: str, name: str, body: dict | None = None) -> dict:
        return await self.ring.play(None, method, name, body, seat=code)

    async def _state_page(self, code: str, base: str, notice: str = "") -> Response:
        try:
            s = await self._call(code, "GET", "state")
        except ApiError as e:
            if e.status == 409:  # a code not yet joined
                return self._page((notice + "\n" if notice else "") + join_page(base, self.public_url))
            if e.status == 404:
                return self._page(GONE, 404)
            raise
        return self._page(render(s, base, self.public_url, notice))

    def route(self, action: str):
        async def handle(request: Request) -> Response:
            p = request.path_params
            code = p["code"]
            if not CODE.fullmatch(code):
                return self._page(GONE, 404)
            if request.method == "HEAD":  # a link preview's probe: no move, no join
                return self._page("")
            base = f"{self.public_url}{PLAY_PATH}/{code}"
            try:
                try:
                    self.ring.take_seat(code)
                except ApiError as e:
                    return self._page(f"Slow down: {e.body['error']}. Wait a second, then open: {base}\n", 429, e.headers)
                if action == "state":
                    return await self._state_page(code, base)
                if action == "join":
                    try:  # joined already (the code's state answers): a second join changes nothing, the name included
                        s = await self._call(code, "GET", "state")
                        return self._page(render(s, base, self.public_url, "You had already joined; this changes nothing, your name included."))
                    except ApiError as e:
                        if e.status != 409:
                            raise
                    s = await self._call(code, "POST", "join", {"name": request.query_params.get("name", "")})
                    nxt = s["next"]
                    return self._page(render(s, base, self.public_url, "Done: you took the seat.")
                                      + f"\nAfter playing: {nxt['text']} AGENTS.md: {nxt['agents']} SDK.md: {nxt['sdk']}\n")
                hand = p["hand"]
                if action == "next":
                    body = {"hand": hand}
                    done = "You dealt the next hand"
                else:
                    kind, amount = p["kind"], p.get("amount")
                    if kind not in KINDS or (amount is None) == (kind in ("bet", "raise")):
                        return self._page(f"No such move: {kind}{'/' + str(amount) if amount is not None else ''}. "
                                          f"Use the links the table page gives you: {base}\n", 400)
                    body = {"hand": hand, "step": p["step"], "kind": kind, **({"amount": amount} if amount is not None else {})}
                    done = None
                try:
                    s = await self._call(code, "POST", "next" if action == "next" else "act", body)
                except ApiError as e:
                    if e.status == 409:
                        what = (f"hand {hand}" if action == "next" else f"hand {hand}, decision {p['step']}")
                        return await self._state_page(code, base, f"Nothing was played: that link was for {what}, "
                                                                  "and the table has moved on. Here it is now.")
                    if e.status == 400:
                        return await self._state_page(code, base, f"Nothing was played: {e.body['error']}")
                    raise
                return self._page(render(s, base, self.public_url, (done or played(s, p["step"])) + "."))
            except ApiError as e:
                if e.status == 404:
                    return self._page(GONE, 404)
                return self._page(f"The table did not answer ({e.status}): {e.body['error']}. "
                                  f"Try again: {base}\n", e.status if e.status in (400, 409) else 502)

        return handle


class HideCodes(logging.Filter):
    """Our access log's lines with any seat code cut to its prefix: a /play
    URL carries the code, and a log line is no place for it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(CODE.sub("seat_…", a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.msg, str):
            record.msg = CODE.sub("seat_…", record.msg)
        return True


def register_play_routes(server, play: PlayWeb) -> None:
    """The /play pages (GET only; a HEAD does nothing), and the access log
    told to hide seat codes."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HideCodes) for f in access.filters):
        access.addFilter(HideCodes())
    for path, action in (("{code}", "state"), ("{code}/join", "join"), ("{code}/{hand:int}/next", "next"),
                         ("{code}/{hand:int}/{step:int}/{kind}", "act"),
                         ("{code}/{hand:int}/{step:int}/{kind}/{amount:int}", "act")):
        server.custom_route(f"{PLAY_PATH}/{path}", methods=["GET"])(play.route(action))

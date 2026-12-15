"""What an agent sees of its user's six-seat table (the ring table's state,
poker/arena/cmd/ringtable/API.md), cut down to what a decision needs: the
MCP tools ring_table, ring_act, ring_next and ring_join answer with view(state)."""

ROUNDS = ("preflop", "flop", "turn", "river")


def _words(e: dict, name: str) -> str:
    """One action as a line: "Badger raises to 300", "Orca calls 200, all-in"."""
    kind = e["kind"]
    if kind in ("fold", "check"):
        text = f"{name} {kind}s"
    elif kind == "call":
        text = f"{name} calls {e['cost']}"
    elif kind == "bet":
        text = f"{name} bets {e['to']}"
    else:
        text = f"{name} raises to {e['to']}"
    return text + (", all-in" if e.get("allIn") else "")


def view(s: dict) -> dict:
    """The state as the agent reads it. Amounts are chips (100 a big blind),
    as act's amount is; a seat's "in_round" is its chips in this betting
    round, which a raise's "to" amount counts from. Once a hand is over, a
    bet no one called ("returned") is back with its seat: in neither the
    pot nor that seat's "in_round". (The state's put and inRound count it,
    as chips put in: API.md. A hand dealt out to the river after its
    all-ins has a new round's inRound, 0, so only what is still in the
    round comes off it.)"""
    seats = s["seats"]
    you = s.get("you")
    ret = s.get("returned") or {"seat": -1, "amount": 0}  # only ever there once a hand is over (API.md)
    out = {
        "table": s["table"],
        "hand": s["hand"],
        "step": s["step"],  # with table and hand, names the decision: ring_act's table, hand and step
        "over": s["over"],
        "done": s["done"],
        "your_turn": s.get("legal") is not None,
    }
    if not s["over"] and s.get("legal") is None:  # another person's turn: the table waits for them, not you
        out["waiting_on"] = {"seat": s["toAct"], "name": seats[s["toAct"]]["name"], "seconds": s.get("waited", 0)}
    if you is not None:
        out["your_seat"] = you
        out["your_cards"] = seats[you]["cards"]
    out["board"] = s["board"]
    out["round"] = ROUNDS[s["round"]] if s["hand"] else None
    out["pot"] = sum(x["put"] for x in seats) - ret["amount"]
    out["button"] = s["button"]
    out["seats"] = [
        {"seat": x["chair"], "name": x["name"], "stack": x["stack"], "in_round": x["inRound"] - (min(ret["amount"], x["inRound"]) if x["chair"] == ret["seat"] else 0),
         "folded": x["folded"],
         "all_in": x["allIn"], **({"cards": x["cards"]} if x["cards"] and x["chair"] != you else {}),
         **({"ai": True} if (x.get("ai") or {}).get("status") == "seated" else {})}
        for x in seats
    ]
    if s.get("legal") is not None:
        out["legal"] = s["legal"]
    actions = [f"{seats[b['seat']]['name']} posts {'the small' if k == 0 else 'the big'} blind, {b['amount']}"
               for k, b in enumerate(s["blinds"])]
    round_ = 0
    for e in s["events"]:
        if e["round"] > round_:
            round_ = e["round"]
            actions.append(f"-- {ROUNDS[round_]}")
        actions.append(_words(e, seats[e["seat"]]["name"]))
    out["actions"] = actions
    if s["over"] and s["hand"]:
        out["result"] = [
            {"seat": x["chair"], "name": x["name"], "net": x["won"] - x["put"],
             **({"holds": x["holds"]} if x.get("holds") else {})}
            for x in seats if x["put"] or x["won"]
        ]
        if ret["amount"]:
            out["returned"] = {"seat": ret["seat"], "amount": ret["amount"]}
        out["score"] = [{"seat": x["chair"], "name": x["name"], "hands": x["hands"], "net": x["net"], "rebuys": x["rebuys"]}
                        for x in seats]
    if s["done"]:
        out["stopped"] = s.get("stopped", "")
    return out

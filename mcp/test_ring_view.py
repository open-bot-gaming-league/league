"""ring_view.view: the agent's view of a ring table state (API.md shape).

    python -m pytest mcp/test_ring_view.py -q
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ring_view import view


def seat(c, name, **kw):
    s = {"chair": c, "name": name, "start": 20000, "stack": 20000, "put": 0, "won": 0, "inRound": 0, "folded": False,
         "allIn": False, "cards": [], "hands": 3, "net": 0, "rebuys": 0}
    return {**s, **kw}


def test_a_finished_hand_names_every_action_and_the_result():
    s = {"table": "t", "hand": 3, "over": True, "done": False, "you": 0, "round": 3, "toAct": -1, "step": 6,
         "button": 5, "board": ["7c", "9d", "Kh", "2s", "Ad"], "showdown": True,
         "blinds": [{"seat": 0, "amount": 50}, {"seat": 1, "amount": 100}],
         "events": [{"seat": 2, "round": 0, "kind": "fold", "to": 0, "cost": 0, "allIn": False},
                    {"seat": 3, "round": 0, "kind": "raise", "to": 300, "cost": 300, "allIn": False},
                    {"seat": 0, "round": 0, "kind": "call", "to": 300, "cost": 250, "allIn": False},
                    {"seat": 1, "round": 0, "kind": "fold", "to": 100, "cost": 0, "allIn": False},
                    {"seat": 0, "round": 1, "kind": "bet", "to": 19700, "cost": 19700, "allIn": True},
                    {"seat": 3, "round": 1, "kind": "call", "to": 5000, "cost": 4700, "allIn": True}],
         "pots": [{"amount": 10100, "eligible": [0, 3]}], "returned": {"seat": 0, "amount": 15000},
         "seats": [seat(0, "You", put=20000, won=25100, stack=25100, allIn=True, cards=["As", "Ad"], holds="three of a kind", net=5100),
                   seat(1, "Badger", put=100, stack=19900, folded=True, net=-100),
                   seat(2, "Orca", folded=True),
                   seat(3, "Jaguar", start=5000, put=5000, stack=0, allIn=True, cards=["Kd", "Kc"], holds="a pair", net=-5000),
                   seat(4, "Cheetah", folded=True), seat(5, "Anglerfish", folded=True)]}
    v = view(s)
    assert v["your_cards"] == ["As", "Ad"] and v["round"] == "river" and v["pot"] == 10100 and not v["your_turn"]
    assert v["actions"] == ["You posts the small blind, 50", "Badger posts the big blind, 100", "Orca folds",
                            "Jaguar raises to 300", "You calls 250", "Badger folds", "-- flop",
                            "You bets 19700, all-in", "Jaguar calls 4700, all-in"]
    assert v["seats"][3]["cards"] == ["Kd", "Kc"] and "cards" not in v["seats"][0] and "cards" not in v["seats"][1]
    assert v["result"] == [{"seat": 0, "name": "You", "net": 5100, "holds": "three of a kind"},
                           {"seat": 1, "name": "Badger", "net": -100},
                           {"seat": 3, "name": "Jaguar", "net": -5000, "holds": "a pair"}]
    assert v["returned"] == {"seat": 0, "amount": 15000}
    assert [x["in_round"] for x in v["seats"]] == [0] * 6  # dealt out to the river: a new round
    assert v["score"][3] == {"seat": 3, "name": "Jaguar", "hands": 3, "net": -5000, "rebuys": 0}
    assert "legal" not in v and "stopped" not in v


def test_a_decision_shows_legal_and_no_result():
    s = {"table": "t", "hand": 1, "over": False, "done": False, "you": 0, "round": 0, "toAct": 0, "step": 2,
         "button": 4, "board": [], "showdown": False, "blinds": [{"seat": 5, "amount": 50}, {"seat": 0, "amount": 100}],
         "events": [], "pots": [], "legal": {"fold": False, "check": True, "wager": "raise", "minTo": 200, "maxTo": 20000},
         "seats": [seat(0, "You", put=100, inRound=100, stack=19900, cards=["2c", "7d"])] + [seat(c, f"B{c}") for c in range(1, 6)]}
    v = view(s)
    assert v["your_turn"] and v["legal"]["minTo"] == 200 and v["seats"][0]["in_round"] == 100
    assert "result" not in v and "score" not in v and v["round"] == "preflop"


def uncalled():
    """A finished hand whose last bet no one called: Jaguar raises to 400,
    Badger calls from the big blind, You fold the small blind; on the flop
    Badger checks, Jaguar bets 550 and Badger folds. 1400 chips went in, 550
    of them come back to Jaguar, and Jaguar wins the 850 pot."""
    return {"table": "t", "hand": 4, "over": True, "done": False, "you": 0, "round": 1, "toAct": -1, "step": 6,
            "button": 3, "board": ["7c", "9d", "Kh"], "showdown": False,
            "blinds": [{"seat": 0, "amount": 50}, {"seat": 1, "amount": 100}],
            "events": [{"seat": 3, "round": 0, "kind": "raise", "to": 400, "cost": 400, "allIn": False},
                       {"seat": 0, "round": 0, "kind": "fold", "to": 50, "cost": 0, "allIn": False},
                       {"seat": 1, "round": 0, "kind": "call", "to": 400, "cost": 300, "allIn": False},
                       {"seat": 1, "round": 1, "kind": "check", "to": 0, "cost": 0, "allIn": False},
                       {"seat": 3, "round": 1, "kind": "bet", "to": 550, "cost": 550, "allIn": False},
                       {"seat": 1, "round": 1, "kind": "fold", "to": 0, "cost": 0, "allIn": False}],
            "pots": [{"amount": 850, "eligible": [3]}], "returned": {"seat": 3, "amount": 550},
            "seats": [seat(0, "You", put=50, stack=19950, folded=True, net=-50, cards=["2c", "7d"]),
                      seat(1, "Badger", put=400, stack=19600, folded=True, net=-400),
                      seat(2, "Orca", folded=True),
                      seat(3, "Jaguar", put=950, won=1400, inRound=550, stack=20450, net=450),
                      seat(4, "Cheetah", folded=True), seat(5, "Anglerfish", folded=True)]}


def test_an_uncalled_bet_is_in_neither_the_pot_nor_the_bettors_in_round():
    s = uncalled()
    assert sum(p["amount"] for p in s["pots"]) + s["returned"]["amount"] == sum(x["put"] for x in s["seats"])  # API.md
    v = view(s)
    assert v["pot"] == 850 and v["returned"] == {"seat": 3, "amount": 550}
    assert v["seats"][3]["in_round"] == 0 and v["seats"][1]["in_round"] == 0
    assert {r["name"]: r["net"] for r in v["result"]} == {"You": -50, "Badger": -400, "Jaguar": 450}
    # The same seats in play (before the bet came back): the bet is in.
    s.pop("returned")
    s["over"], s["pots"] = False, []
    v = view(s)
    assert v["pot"] == 1400 and v["seats"][3]["in_round"] == 550


def test_a_returned_bet_leaves_the_others_in_round_alone():
    """A preflop fold-around: Jaguar raises to 300 and the blinds fold. 200
    of Jaguar's 300 comes back; the blinds' 50 and 100 stay theirs in the
    round, and Jaguar's in_round is the 100 that was called."""
    s = {"table": "t", "hand": 5, "over": True, "done": False, "you": 0, "round": 0, "toAct": -1, "step": 6,
         "button": 4, "board": [], "showdown": False,
         "blinds": [{"seat": 0, "amount": 50}, {"seat": 1, "amount": 100}],
         "events": [{"seat": 2, "round": 0, "kind": "fold", "to": 100, "cost": 0, "allIn": False},
                    {"seat": 3, "round": 0, "kind": "raise", "to": 300, "cost": 300, "allIn": False},
                    {"seat": 4, "round": 0, "kind": "fold", "to": 300, "cost": 0, "allIn": False},
                    {"seat": 5, "round": 0, "kind": "fold", "to": 300, "cost": 0, "allIn": False},
                    {"seat": 0, "round": 0, "kind": "fold", "to": 300, "cost": 0, "allIn": False},
                    {"seat": 1, "round": 0, "kind": "fold", "to": 300, "cost": 0, "allIn": False}],
         "pots": [{"amount": 250, "eligible": [3]}], "returned": {"seat": 3, "amount": 200},
         "seats": [seat(0, "You", put=50, inRound=50, stack=19950, folded=True, net=-50, cards=["2c", "7d"]),
                   seat(1, "Badger", put=100, inRound=100, stack=19900, folded=True, net=-100),
                   seat(2, "Orca", folded=True),
                   seat(3, "Jaguar", put=300, won=450, inRound=300, stack=20150, net=150),
                   seat(4, "Cheetah", folded=True), seat(5, "Anglerfish", folded=True)]}
    assert sum(p["amount"] for p in s["pots"]) + s["returned"]["amount"] == sum(x["put"] for x in s["seats"])  # API.md
    v = view(s)
    assert v["pot"] == 250 and v["returned"] == {"seat": 3, "amount": 200}
    assert [x["in_round"] for x in v["seats"]] == [50, 100, 0, 100, 0, 0]

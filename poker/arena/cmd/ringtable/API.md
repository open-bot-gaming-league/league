# cmd/ringtable: the HTTP API

A six-seat ring table to watch. Six bots from the server's pool sit down;
the page asks for one hand at a time and plays it out, so the page sets the
pace. All paths are relative to wherever the page is served from, so the
page calls `api/...`, never `/api/...`.

Amounts are chips: the blinds are 50/100, so 100 chips are a big blind.
Chairs are numbered 0 to 5 clockwise; the button moves one chair a hand.
Cards are two characters, rank then suit: `As`, `Td`, `2c`.

| request | body or query | answer |
|---|---|---|
| `GET api/info` | | `{seats, smallBlind, bigBlind, buyIn, hands, pool}`: `hands` is the most a table plays; `pool` the bots' names. |
| `POST api/new` | `{seed}`, a decimal string (`"77"`), or `{}` for any | a state with `hand` 0: the table, seated, no hand played yet. The same seed seats the same bots and deals the same cards. A seed is a 64-bit number, sent both ways as a string, because a JavaScript number cannot hold every one. |
| `GET api/state?table=ID` | | the table's state. |
| `POST api/next` | `{table, hand}` | a state: the next hand, played to its end. `hand` is the hand the page has, so a second ask for the same hand is refused (409) rather than skipping one. |

Errors are `{error}` with status 400 (bad input), 404 (no such table: it
closed when idle or crowded out, or the server restarted; open a new one),
409 (not the hand the table is at, or the table has ended).

A state:

```
{
  "table": "9f…", "seed": "5",
  "hand": 12,                  // the hand played, from 1; 0 before the first
  "done": false, "stopped": "",// once done: "cap"
  "button": 3,
  "blinds": [{"seat": 4, "amount": 50}, {"seat": 5, "amount": 100}],   // what each blind posted
  "board": ["7c","9d","Kh","2s","Ad"],   // dealt: 0, 3, 4 or 5 cards
  "showdown": true,
  "seats": [{
    "chair": 0, "name": "Dove",
    "start": 20000, "stack": 19700,      // chips as the hand began, and after it (before any rebuy)
    "put": 300, "won": 0,                // chips put in, and taken from the pots
    "folded": true, "allIn": false,
    "cards": ["As","Kd"],                // a watched table shows every seat's cards
    "holds": "",                         // at a showdown, what a seat still in holds: "two pair"
    "hands": 12, "net": -450, "rebuys": 0, // since it sat down; rebuys count as chips put in
    "fault": ""                          // set once it has stopped for good: it stands up after this hand
  }, …],                                 // six, by chair
  "events": [{"seat": 0, "round": 0, "kind": "raise", "to": 300, "cost": 300, "allIn": false}, …],
                               // in order; round 0-3; kind fold, check, call, bet (a round's first wager
                               // after the flop), raise; to: the seat's chips in the round after it; cost: chips added
  "pots": [{"amount": 900, "eligible": [0, 2, 3]}, {"amount": 400, "eligible": [2, 3]}],
                               // main pot first, then side pots, as the hand left them
  "returned": {"seat": 2, "amount": 500}   // a bet no one called, back to its seat; absent if none
}
```

A seat's chips add up: `stack = start - put + won`. The blinds, the events'
costs, the pots and `returned` all add up to the chips put in.

A bot that stops for good (a crash, a time-out) stands up after the hand:
its chips go with it, and a bot drawn from the pool takes the chair with a
fresh buy-in. A seat that runs out of chips buys in again in place.

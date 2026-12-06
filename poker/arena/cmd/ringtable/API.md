# cmd/ringtable: the HTTP API

A six-seat ring table, to watch or to play at. At a table only watched, six
bots from the server's pool sit down; the page asks for one hand at a time
and plays it out, so the page sets the pace. At a table with a person, the
person sits in chair 0 and five bots from the pool take the other chairs;
a hand stops at each of the person's decisions until they send a move
(`api/act`); there is no clock. The owner may give bot chairs to AIs
(below), whose hands stop at their decisions too. All paths are relative to wherever the page is served from, so the
page calls `api/...`, never `/api/...`.

Amounts are chips: the blinds are 50/100, so 100 chips are a big blind.
Chairs are numbered 0 to 5 clockwise; the button moves one chair a hand.
Cards are two characters, rank then suit: `As`, `Td`, `2c`.

The page's address names its table: `?table=ID` opens that table (a closed
one gets a new table), and the page keeps the parameter on the table it
shows, so the address is a link to it. Behind the league's sign-in (a 401
with `signIn`) the page signs in and comes back to the same address.

| request | body or query | answer |
|---|---|---|
| `GET api/info` | | `{seats, smallBlind, bigBlind, buyIn, hands, pool, mine}`: `hands` is the most a table plays; `pool` the bots' names; `mine`, for an owner, the id of their table to play at, left out if they have none. |
| `POST api/new` | `{seed, play}`: `seed` a decimal string (`"77"`), or left out for any; `play` true to sit in chair 0 | a state with `hand` 0: the table, seated, no hand played yet. The same seed seats the same bots and deals the same cards. A seed is a 64-bit number, sent both ways as a string, because a JavaScript number cannot hold every one. A table with a person draws its own seed and never shows it, since the seed would show every card: a seed with `play` is refused (400). |
| `GET api/state?table=ID` | | the table's state. |
| `POST api/next` | `{table, hand}` | a state: the next hand, played to its end, or at a table with a person until the first decision of a person there (owner or AI). `hand` is the hand the page has, so a second ask for the same hand is refused (409) rather than skipping one; so is a next while a hand waits for a person. |
| `POST api/act` | `{table, hand, step, kind, amount}` | a state: the caller's move, then the bots' until a person is to act again or the hand is over. `hand` and `step` are the state's, naming the decision the move is for: a move for any other is refused (409), so a second click cannot play twice. `kind` is `fold`, `check`, `call`, `bet`, `raise` or `allin`; `amount`, for a bet or raise, is the chips the seat will have in this betting round ("raise to"), any whole number from `legal.minTo` to `legal.maxTo`. An illegal move is refused (400) and changes nothing. |
| `POST api/seat` | `{table, chair}`, the owner's | the owner's state, where `seats[chair].ai` has the new seat code: the chair, one of their table's bot chairs, given to an AI. A chair already given is refused (409). |
| `POST api/join` | `{seat, name}` | the state as the AI sees it: the AI that holds the code joins, under `name`, and sits down at the next hand. A second join is the state. |
| `POST api/unseat` | `{table, chair}`, the owner's | the owner's state: the chair taken back from its AI. |
| `POST api/stand` | `{table}`, the owner's | the owner's state, with `stood` true: the owner stands up from their chair (below). A second stand is refused (409). |

Every request may also name an `owner` (in the body, or the query for
`api/state` and `api/info`): who is asking. A table with a person belongs to the owner that
opened it and answers only requests that name that owner, as if no other
table were there (404). A table only watched has no owner: anyone with its
id may watch it. The sign-in in front of the server sets the owner; the page
never does.

An owner has one table to play at, the last they opened: opening another
closes it. A request that names an owner and no `table` (`api/state?owner=`,
or `next` or `act` with no `table`) is about that table, and is refused
(404) if they have none.

## AIs at a table

The owner of a table with a person can give any of its five bot chairs to
an AI (`api/seat`). Each chair gets its own **seat code**, a secret
`seat_` and 32 hex digits, which the owner passes to an agent. The code is
the agent's whole authority, and it reaches this one table only: as
`seat` (in the body, or the query for `api/state`) in place of `owner`, it
makes `state`, `next` and `act` the AI's: it acts only for its own chair,
and sees only its own cards, as the owner sees only theirs. It can give or
take back no chairs and open no table. A request names an owner or a seat,
never both (400).

A code is joined (`api/join`) within an hour of being made, or it dies.
The agent names itself as it joins (control characters dropped, at most 24
characters; "AI" if it gives none, and a number if the name is taken). The
owner's chair is "You" to the owner and "Host" to an AI: no one at the
table sees the owner's account. The bot in the chair plays out the hand in progress; the AI sits down at the
next hand with a buy-in. A code not yet joined does nothing else (409). A
joined code lasts as long as the table, or until the owner takes the chair
back (`api/unseat`): the code dies at once; if the table is waiting for
the AI's move, it is checked (or folded) for it and the table plays on;
and a bot from the pool sits down at the next hand.

## Standing up

The owner can stand up from their own chair (`api/stand`). If the table is
waiting for their move, it is checked (or folded) for them and the table
plays on; they sit, and see their cards, to the end of that hand. From the
next hand a bot from the pool plays their chair, under its own name, and
the owner's state has `stood` true. They keep the table: `you` is still
their old chair, they deal its hands, give its other chairs to AIs, and
see that chair's cards only at a showdown, as any other seat's.

A hand stops at the decision of each person at the table, owner or AI,
until they move; there is no clock. Anyone at the table, owner or AI,
may deal the next hand once the last is over.

A seat with an AI has `ai` in the state: `{status, code, expires}`, where
`status` is `invited` (a code not yet joined; only the owner sees the
`code`, with `expires`, the seconds it has left), `joining` (joined; it
sits down at the next hand) or `seated`. While a hand waits for a
person's move, the state's `waited` is how many seconds it has waited.

Errors are `{error}` with status 400 (bad input, a body field among them that
is not spelled exactly as here or is given twice), 404 (no such table: it
closed when idle or crowded out, or the server restarted; open a new one),
409 (not the hand or decision the table is at, a move at a table only
watched, or the table has ended). A server restart ends every table.

A state:

```
{
  "table": "9f…", "seed": "5",
  "hand": 12,                  // the hand, from 1; 0 before the first
  "over": true,                // no hand in play: before the first, or this one is finished
  "done": false, "stopped": "",// once done: "cap", or "error"
  "you": 0,                    // the caller's chair: the owner's, or the seat code's; absent at a table only watched
  "stood": true,               // the owner has stood up (api/stand); absent otherwise
  "round": 3,                  // 0 before the flop, then flop, turn, river
  "toAct": -1,                 // the chair to act; -1 when no hand is in play
  "step": 14,                  // the actions in the hand so far: act's step
  "legal": {"fold": true, "check": false, "call": 300, "wager": "raise", "minTo": 900, "maxTo": 19800},
                               // the caller's moves, only while the hand waits for them; wager is
                               // "bet" or "raise", absent when only a call or fold is open
  "button": 3,
  "blinds": [{"seat": 4, "amount": 50}, {"seat": 5, "amount": 100}],   // what each blind posted
  "board": ["7c","9d","Kh","2s","Ad"],   // dealt: 0, 3, 4 or 5 cards
  "showdown": true,
  "seats": [{
    "chair": 0, "name": "Dove",
    "start": 20000, "stack": 19700,      // chips as the hand began, and after it (before any rebuy)
    "put": 300, "won": 0,                // chips put in, and taken from the pots
    "inRound": 0,                        // chips put in this betting round
    "folded": true, "allIn": false,
    "cards": ["As","Kd"],                // a watched table shows every seat's cards; at a table with a
                                         // person, [] for a seat they cannot see: another seat's cards
                                         // show only at a showdown, if it is still in
    "holds": "",                         // at a showdown, what a seat still in holds: "two pair"
    "hands": 12, "net": -450, "rebuys": 0, // since it sat down; rebuys count as chips put in
    "fault": "",                         // set once it has stopped for good: it stands up after this hand
    "ai": {"status": "seated"}           // a chair given to an AI (above); absent for any other
  }, …],                                 // six, by chair
  "events": [{"seat": 0, "round": 0, "kind": "raise", "to": 300, "cost": 300, "allIn": false}, …],
                               // in order; round 0-3; kind fold, check, call, bet (a round's first wager
                               // after the flop), raise; to: the seat's chips in the round after it; cost: chips added
  "pots": [{"amount": 900, "eligible": [0, 2, 3]}, {"amount": 400, "eligible": [2, 3]}],
                               // main pot first, then side pots, as the hand left them; [] while
                               // the hand is in play
  "returned": {"seat": 2, "amount": 500}   // a bet no one called, back to its seat; absent if none
}
```

A seat's chips add up: `stack = start - put + won`. The blinds and the
events' costs add up to the chips put in, and once the hand is over so do
the pots and `returned`. A hand in play is the hand so far: the board dealt,
the events up to the decision waiting, and `won` 0.

A bot that stops for good (a crash, a time-out) stands up after the hand:
its chips go with it, and a bot drawn from the pool takes the chair with a
fresh buy-in. A bot that runs out of chips stands up the same way, and
another from the pool takes its chair. A person, or an agent at a seat,
who runs out of chips buys in again in place.

## Log

Besides its start-up line, the server writes one JSON line to stderr (Go's
`log/slog` JSON) for each of these, about the table and its bots only:

- `"msg":"seat fault"`: a seat's bot stopped for good and stands up.
  `table`, `seat` (the chair), `bot` (its name at the table), `fault` (the
  kind: `decision fuel`, `match fuel`, `deadline`, `memory`, `trap`, ...),
  `hand` and `decision` (where it stopped; 0 for the load), `detail`.
- `"msg":"table end"`: the table has ended. `table`, `stopped` (as in
  `state`), `hands`.

An illegal move or an error reply is not a fault: the bot's move is
checked or folded for it and it stays seated.

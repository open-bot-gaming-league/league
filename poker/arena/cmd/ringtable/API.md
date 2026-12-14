# cmd/ringtable: the HTTP API

A six-seat ring table, to watch or to play at. At a table only watched, six
bots from the server's pool sit down; the page asks for one hand at a time
and plays it out, so the page sets the pace. A table watched by its owner
(one they open to watch, below) is theirs all the same: they may sit down at
it, or give its chairs to AIs or other bots, at any time. At a table with a
person, the person sits in chair 0 and five bots from the pool take the other chairs;
a hand stops at each of the person's decisions until they send a move
(`api/act`); there is no clock. The owner says who holds each chair
(below): they may move to another chair, give chairs to AIs, whose hands
stop at their decisions too, share their own chair with an AI, or give a
chair to a bot of their choosing. All paths are relative to wherever the page is served from, so the
page calls `api/...`, never `/api/...`.

Amounts are chips: the blinds are 50/100, so 100 chips are a big blind.
Chairs are numbered 0 to 5 clockwise; the button moves one chair a hand.
Cards are two characters, rank then suit: `As`, `Td`, `2c`.

The page shows its user's table, which the server in front of it (the
league's site) finds by who is signed in: its address names no table. It
opens a new table when there is none. Behind the league's sign-in (a 401
with `signIn`) the page signs in and comes back to the same address.

| request | body or query | answer |
|---|---|---|
| `GET api/info` | | `{seats, smallBlind, bigBlind, buyIn, hands, pool, mine, versions}`: `hands` is the most a table plays; `pool` the bots' names; `mine`, for an owner, the id of their table (to play at, or one they watch), left out if they have none; `versions` true if a chair may hold a coach's version (with `-snapshots` only, below), left out if not. |
| `POST api/new` | `{seed, play}`: `seed` a decimal string (`"77"`), or left out for any; `play` true to sit in chair 0 | a state with `hand` 0: the table, seated, no hand played yet. The same seed seats the same bots and deals the same cards. A seed is a 64-bit number, sent both ways as a string, because a JavaScript number cannot hold every one. A table with an owner draws its own seed and never shows it, since the seed would show every card to whoever sits down: a seed with `play` is refused (400). Without `play`, an owner and no seed open a table the owner only watches for now, in no chair, but owns (below); a seed opens a table only watched, no one's. |
| `GET api/state?table=ID` | | the table's state; with `owner` and no `table`, the owner's table (404 if they have none). |
| `POST api/next` | `{table, hand}` | a state: the next hand, played to its end, or at a table with a person until the first decision of a person there (owner or AI). `hand` is the hand the page has, so a second ask for the same hand is refused (409) rather than skipping one; so is a next while a hand waits for a person. While a coach's version the table needs is still loading (below) nothing is dealt: the answer is the state as it is, and the page asks again; a hand it held up plays on from where it stopped. |
| `POST api/act` | `{table, hand, step, kind, amount}` | a state: the caller's move, then the bots' until a person is to act again or the hand is over. `hand` and `step` are the state's, naming the decision the move is for: a move for any other is refused (409), so a second click cannot play twice. `kind` is `fold`, `check`, `call`, `bet`, `raise` or `allin`; `amount`, for a bet or raise, is the chips the seat will have in this betting round ("raise to"), any whole number from `legal.minTo` to `legal.maxTo`. An illegal move is refused (400) and changes nothing. |
| `POST api/chair` | `{table, chair, to, version}`, the owner's | the owner's state: who holds the chair from the next hand (below). `to` is `me`, `agent`, `both`, `bot`, `bot:<name>` or `version`, with `version` given for `version` and only then. For `agent` and `both`, `seats[chair].ai` has the new seat code. |
| `POST api/reset` | `{table}`, the owner's | the owner's state: Reset stats. Every seat's `hands`, `net` and `rebuys` count again from 0, for the player sitting there now; one who sits down later counts from sitting down. Stacks, seats and the hand go on. `reset` in a state is the hand it was made after. |
| `POST api/join` | `{seat, name}` | the state as the AI sees it: the AI that holds the code joins, under `name`, and sits down at the next hand. A second join is the state. |

Every request may also name an `owner` (in the body, or the query for
`api/state` and `api/info`): who is asking. A table with an owner (one
opened to play, or opened by an owner to watch with no seed) belongs to the
owner that opened it and answers only requests that name that owner, as if
no other table were there (404). A table only watched (opened with a seed,
or with no owner) has no owner: anyone with its id may watch it. The
sign-in in front of the server sets the owner; the page never does.

An owner has one table, to play at or to watch, the last they opened:
opening another closes it. A request that names an owner and no `table` (`api/state?owner=`,
or `next` or `act` with no `table`) is about that table, and is refused
(404) if they have none.

## Who holds each chair

The owner of a table says who holds each of its six chairs, whether
they sit at it or only watch it (`api/chair`, with `chair` and `to`):

- `me`: the owner sits there. They sit in one chair at a time: the chair
  they sat in before goes to a bot from the pool. An owner who only watches
  the table (they opened it to watch, in no chair) sits down from the next
  hand, never at once: they have seen every card of the hand in play. In their own chair while
  an agent shares it, `me` takes it back from the agent alone; there
  already, alone, it is refused (409).
- `agent`: the chair goes to an AI. It gets its own **seat code** (below),
  which the owner passes to an agent. A chair whose code is still good is
  refused (409): give it to someone else first. So is the owner's own
  chair while they stand (sit down in it first, then use `both`).
- `both`: the owner sits there (moving to it, if it is another chair) and
  shares it with an agent, which gets a seat code for it. Owner and agent
  may each move for the chair and deal the next hand.
- `bot` or `bot:<name>`: a bot from the pool, drawn at random from those
  not at the table, or the one named (`api/info` lists the pool; a name not in it is refused, 400). The
  owner's own chair given to a bot stands them up (below). A chair given
  to someone who has not sat down yet, where a bot still sits, is left to
  that bot when `to` is `bot`.
- `version`: one of the coach's checked versions of their bot, given as
  `version` (below, "Coaches' versions"). It sits down at the next hand
  once it has loaded; until then its chair's `loading` names it.

Whoever held the chair leaves it at once. If the table is waiting for
their move, it is checked (or folded) for them and the table plays on;
they sit to the end of that hand, and see its cards unless they are the
owner moving to another chair (`you` is the new chair at once). Who comes
next sits down at the next hand. A table only watched (no one's), or one
that has ended, is refused (409).

### Seat codes

A seat code is a secret `seat_` and 32 hex digits. The code is the
agent's whole authority, and it reaches this one table only: as `seat`
(in the body, or the query for `api/state`) in place of `owner`, it makes
`state`, `next` and `act` the AI's: it acts only for its own chair, and
sees only its own cards, as the owner sees only theirs. It can say who
holds no chair and open no table. A request names an owner or a seat,
never both (400).

A code is joined (`api/join`) within an hour of being made, or it dies.
The agent names itself as it joins (control characters dropped, at most 24
characters; "AI" if it gives none, and a number if the name is taken,
in any case: "host" is "host 2"). The
owner's chair is "You" to the owner and "Host" to anyone else: no one at
the table sees the owner's account. An agent sharing the owner's chair is
there as it joins, and the chair reads "You & <name>" to the owner and the
agent once the agent has dealt or moved. The agent has the owner's chair, not
their authority: its state, like any AI's, shows no seat code and no
`stood` or `arriving`. Any other chair's bot plays out
the hand in progress; the AI sits down at the next hand with a buy-in. A
code not yet joined does nothing else (409). A joined code lasts as long
as the table, or until the owner gives its chair to someone else: the
code dies at once.

### Standing up

The owner stands up by giving their chair to a bot. From the next hand
that bot plays it, under its own name, and the owner's state has `stood`
true. They keep the table: `you` is still their old chair, they deal its
hands, and say who holds its chairs. `me` for that chair sits them back down:
at once, if the hand they stood up in is still in play; else from the
next hand.

### Whose cards an owner sees

An owner sees their own chair's cards, and another seat's only at a
showdown, if it is still in, while any person, owner or AI, holds a chair
in the hand. In a hand no person plays (they opened the table to watch, or
stood up, and no AI sits at it) they only watch, and see every seat's
cards, as at a table only watched. An AI sees only its own chair's.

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
watched, or the table has ended), 503 with `busy` (no room: "Room" below).
A server restart ends every table.

A state:

```
{
  "table": "9f…", "seed": "5",
  "hand": 12,                  // the hand, from 1; 0 before the first
  "over": true,                // no hand in play: before the first, or this one is finished
  "done": false, "stopped": "",// once done: "cap", or "error"
  "reset": 40,                 // the hand after which the owner last reset the numbers (api/reset); absent if never
  "log": [{"hand": 39, "board": ["As","Kd","2c","7h","9s"],    // api/state only: the hand log's last 60 lines (fewer if they pass 16 KiB of JSON), oldest first; a note at most 600 bytes
           "wins": [{"name": "Bass", "got": 300, "holds": "a pair of aces", "cards": ["Ah","7d"]}]}, // got: from the pots, a bet no one called left out; holds, cards: at a showdown
          {"hand": 40, "note": "Mine v3 stopped: fuel at decision 2 (hand 1): ..."}],  // a seat that stopped; the owner's seat's name is Host to anyone else
  "owner": true,               // the caller owns the table: says who holds its chairs (api/chair); absent otherwise
  "you": 0,                    // the caller's chair: the owner's, or the seat code's; absent while they hold none
  "stood": true,               // the owner sits in no chair (api/chair); absent otherwise
  "arriving": true,            // the owner sits down in chair `you` at the next hand (api/chair me, to
                               // another chair); someone else plays it until then; absent otherwise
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
    "chair": 0, "name": "Bass",
    "start": 20000, "stack": 19700,      // chips as the hand began, and after it (before any rebuy)
    "put": 300, "won": 0,                // chips put in, and taken from the pots
    "inRound": 0,                        // chips put in this betting round
    "folded": true, "allIn": false,
    "cards": ["As","Kd"],                // a watched table shows every seat's cards (above: whose cards an owner
                                         // sees); else [] for a seat they cannot see: another seat's cards
                                         // show only at a showdown, if it is still in
    "holds": "",                         // at a showdown, what a seat still in holds: "two pair"
    "hands": 12, "net": -450, "rebuys": 0, // since it sat down, or the reset if it sat down before; rebuys count as chips put in
    "off": 0,                            // chips moved off the table since it sat down: between hands a seat
                                         // above 400 bb keeps 400 bb and moves the rest off, out of any pot's
                                         // reach; counted in net; absent when 0
    "fault": "",                         // set once it has stopped for good: it stands up after this hand
    "left": "Mine v3 stopped: ...",      // to the owner: who stopped in this chair, and why, until they next say who holds it
    "loading": "Mine v3",                // a coach's version still loading for this chair: the one sitting
                                         // there, or the one to sit down next; absent otherwise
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
fresh buy-in. A bot is drawn from the pool's bots
not at the table, seated or waiting for a chair, so no table seats a bot
twice while the pool has one to spare (a random pick that a later change
leaves in two chairs is drawn again before the deal). A bot that failed to load at the
table (its data missing, say) is not drawn there again while another loads.

A seat that runs out of chips, a bot's as well as a person's or an agent's,
buys in again in place before the next hand: it keeps its chair, its name
and its net (`rebuys` goes up by one, and the buy-in counts as chips put
in).

## Coaches' versions

A chair may hold one of a coach's checked versions of their bot as well as
a bot from the pool, on a server with `-snapshots` only (the ring table as
its own service, behind its one caller); without it, a chair given a
version is refused (404). The server keeps no bot files and holds no
credentials: whoever calls it says where each version's files are, and
answers for which versions an owner may seat. A version is

```
{
  "name": "Mine v3",                   // as the table shows it: 1 to 48 characters, no control characters
  "module": "5f…", "data": "c2…",      // its module's and its data's shas (64 hex digits); data left out if none
  "peak": 41943040,                    // its peak memory in bytes, as the league measured it when it checked it
  "files": {                           // where its files are: signed URLs, each good for a few minutes
    "module": "https://…",
    "native": "https://…",             // the league's artifact of its module, if it made one; left out if not
    "data": {"weights.bin": "https://…"}  // each data file, by its path in the data
  }
}
```

A version never measured (no `peak`) is refused (400), and so is one
without its files. Its files come down over https (each at most 128 MiB,
no redirect followed; with `-local-files`, the local stack's, http from
this machine too), and the module and the data are checked against
their shas before anything is compiled. The `native` artifact is machine
code the server runs as it is: only the caller vouches for it, so it must
be one the league made itself, from storage no upload can write, and the
server must have no caller but the site. A seat of a version is limited to twice its peak, at least
256 MiB, and a version that outgrows that stops like any bot that faults.

The table plays on while a version loads: the bot in its chair plays until
the version sits down. When a version is needed to play on (it is in the
next hand's lineup, or sitting in a hand that a restore left in play), the
table waits for it: `api/next` deals nothing until it has loaded. A
version that does not load (a file that would not come down or is not its
sha, a module that would not compile, a bot that would not start) stops, as
a bot that faults does: it stands up before the next hand and a bot drawn
from the pool takes its chair; the log says why (below).

## Room

A server opens tables, and seats bots, while it has room for them. With
`-snapshots`, a server holding `-tables` tables refuses another (a `new`,
or a `restore`) with 503 and `{"error", "busy": true}`, rather than close a
table in use: its caller keeps every table and may open it on another
server. An owner's new table, which closes their last, is let in. Without
`-snapshots`, the least recently used table closes instead. Either way a
table not asked about for `-idle` closes.

With `-memory BYTES` (it needs `-snapshots`), each seat's wasm memory is
limited: a pool bot's to half again its peak as `-peak Name=BYTES` gives
it (a seat's whole limit when it has none), a version's to twice its peak
(above). Every bot and version holds its whole limit of the server's
memory from the moment its sandbox is made (a version's, as its load
begins) until the sandbox is gone, whether it waits for a chair beside
whoever sits there or sits in one: one given away while it loads, or whose
table closes, holds it until its load ends. A person or an agent holds
none. Each table also holds one spare, the largest pool bot's limit, from
the moment it opens until it closes: the bot from the pool that takes the
chair of one that stopped (a fault, a version that did not load) takes its
limit from the spare when the server has no room for it. The spare holds
one bot at a time: while a replacement holds it and the server is still
full, another replacement at that table finds no room, and the table ends
with an error, as when a replacement fails to start. A `new` or a `restore` whose spare and bots,
or a chair change whose newcomer, would hold more than `BYTES` in all is
refused busy (503) in the same way. The count is of the seats' wasm memory
only, not of the files kept or the compiled modules, so `-memory` is set
below what the server has, with room for them. A version's files are
kept while any seat holds it, as its memory is: the last to let go of it
deletes them, and the server logs `version's files deleted`. One seated
again comes down again. Its compiled module stays for as long as the
server runs: one for each version it has seated.

## Snapshots

With `-snapshots`, a table can be saved and opened again, on this server
or another with the same pool. Every answer that changed a table (`new`,
`next`, `act`, `chair`, and a `join` that joined) carries `snapshot`: the
table as `api/restore` takes it back. A state read (`api/state`) carries
none. A snapshot holds the table's seed, which shows every card to come,
and its seat codes: it is for the one caller that keeps it (the site), which
takes it off before anything goes on to a page or an agent. Without
`-snapshots` no answer carries one and `api/restore` answers 404.

- `seq` counts the table's snapshots, from 1; `from` is the `seq` of the
  table the change started from. A caller that keeps a table writes a
  snapshot only over the one whose `seq` is its `from` (compare and set),
  so a copy of the table that fell behind can't overwrite a newer one.
- `copy` names this server's copy of the table, made new when the table
  opened or was restored here, and `base` is the `seq` it began at (0 for
  a new table). Two servers can each hold a copy of one table (a restore
  on another server while the first still holds its own), and `from`
  alone can't tell them apart once the one behind has made changes of its
  own. So a caller that keeps a table keeps a snapshot of the copy it kept
  whose `seq` is past the kept one, or one of another copy only when
  `from`, `base` and the kept `seq` are equal (a copy made from exactly the
  table it kept, at its first change); it refuses any other.
- `session` is the table's cards, numbers and each chair's random source
  (session.Snapshot), and the hand in progress as its opening stacks and
  the moves played in it; `deck` is the version of the deal it was dealt
  under. The rest is who holds each chair, who is queued for one, the seat
  codes, and the names in use (the owner's two and every seated, queued
  or AI's name; a name no one holds any more is free again), by name: a
  bot from the pool by its pool name, a coach's version as `version`
  without its `files`.

`POST api/restore {snapshot, versions}` opens the table again, with its id,
its owner and its seat codes, and answers the owner's state at once (with no
snapshot: restoring changes nothing a caller keeps). `versions` gives each
coach's version the snapshot seats again, with fresh `files` (a version is
matched by its name, shas and peak): a version the snapshot seats and
`versions` leaves out is refused (400), and so is one given that it does
not seat. They load apart, each chair `loading` until it has, and the table
plays on once they have (above). Its bots start fresh, with no
memory of the table. A pool bot that failed to load at the table, and was
not drawn there again, may be drawn again: whether a bot loads is the
server's, and on this one it may. So a restored table's random draws are
the old table's only while no bot had failed to load. A hand in progress is played again from its moves,
none of them asked again, and waits where it waited; one dealt under
another version of the deal is void instead: every chair has its chips as
the hand began, the hand counts nowhere, and the next `api/next` deals that
hand number afresh. Between hands the restored table has no last hand to
show: its state has the seats and their numbers, with no board or moves. A
table still open on the server is refused (409): its own copy is newer than
any snapshot. A snapshot that names a bot not in the pool, or whose parts
don't fit together, is refused (400); one the server has no room for is
refused busy (503, "Room" above). A restore may be up to 1 MiB (its
versions' URLs); any other request, 64 KiB.

`POST api/drop {table, copy, owner}` (or `{table, copy, seat}`) lets go
of this server's copy of the table, the one `copy` names (the snapshot's
`copy`): for the caller, when a change made to it was not kept (another
copy moved on first, or the caller refused its snapshot). The next request
about the table finds none here (404), and the caller restores the table
it kept. It answers `{dropped}`: false for a table the server doesn't
have, or not for that owner or seat, or another copy of it, which is no
error. Without `-snapshots` it
answers 404.

`POST api/give {table, owner, to}` hands the owner's table to `to`, where
it is and as it is (seats, stacks, numbers, seat codes): from then on it
is `to`'s play table, and the owner it was given by has none. A table `to`
already had on this server is let go. The caller gives one when someone
who played without an account signs in, so the table goes on as the
account's. It answers `to`'s state with the table's snapshot (now naming
`to`); 400 without an owner, or with `to` missing or the same, 404 for no
such table. Without `-snapshots` it answers 404.

## Log

Besides its start-up line, the server writes one JSON line to stderr (Go's
`log/slog` JSON) for each of these, about the table and its bots only:

- `"msg":"seat fault"`: a seat's bot stopped for good and stands up.
  `table`, `seat` (the chair), `bot` (its name at the table), `fault` (the
  kind: `decision fuel`, `match fuel`, `deadline`, `memory`, `trap`, ...),
  `hand` and `decision` (where it stopped; 0 for the load), `detail`.
- `"msg":"table end"`: the table has ended. `table`, `stopped` (as in
  `state`), `hands`.
- `"msg":"version did not load"`: a coach's version stopped as it loaded.
  `table`, `bot` (its name at the table), `module` (its sha), `fault`
  (`host`: its files, or its module's compile; `start`: its bot would not
  start), `detail`. It stands up before the next hand, with a `seat fault`
  line then.
- `"msg":"fetched"`, `"msg":"bot"`, `"msg":"bots ready"`: a version's files
  came down (`sha`, `bytes`, `ms`), and each version loaded (`name`,
  `module`, `artifact`: `league` or `none`, `precompiled`, `fetch_ms`,
  `load_ms`), as the session job logs its bots.

An illegal move or an error reply is not a fault: the bot's move is
checked or folded for it and it stays seated.

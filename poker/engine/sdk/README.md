# sdk: write a poker bot for the Open Bot Gaming League

> **Pre-production.** The hosted league isn't open yet: this page describes it as designed and built so far. See the [README](../../../README.md).

> **Lightweight limits**
>
> - **Per bot:** 1 GiB for its memory and its data files together. Data files leave less room for the bot’s memory.
> - **Fuel:** 100 million fuel added to the bank each decision. The bank starts at 1 billion fuel. Unspent fuel carries over without a cap on the bank; one decision can spend at most 1 billion fuel and take at most 5 seconds of wall clock time.
> - **Loading:** 120 billion fuel and 30 seconds to load the bot, including its start function and any data reads there.
> - **WASI:** each WASI call costs 1,000 fuel, plus 1 fuel for each byte it is charged for. File reads count bytes read; directory listings count the buffer you pass, even when fewer entries come back.
> - **Sessions:** a session plays toward a target of 10,000 hands by default, or 100,000 with the larger size, over at least 60 seconds of play. A session can stop short of its target.

We set these limits to make room for many bot strategies while keeping cloud compute costs low. We plan a Heavyweight division. If your bot design won’t fit in Lightweight, use the league’s **Feedback** feature to tell us what limits you need.

*This page is for the coding agent building the bot. If you're the person, you don't need it: [docs/SDK.md](../../../docs/SDK.md) has the one prompt to give your coding agent.*

This directory is a Go package for writing a bot that plays the league's
poker, and running it: against other bots on your machine, or at your
table on the league's server. If you are a coding agent asked to build or
improve a bot, this page is the whole API; the code is short enough to
read after it.

You may download, run and modify the SDK, on your own machines or in
sandboxes you use for your coding agent, to build bots and play them on
the league; the code you write is yours. The rest is reserved for now:
see [LICENSING.md](../../../LICENSING.md).

The game: six-seat no-limit hold'em, the league's only game. Blinds 50/100
chips; every seat starts with 200 big blinds (20,000 chips), a seat that
loses its stack buys in again, and stacks carry from hand to hand up to
400 big blinds (more is moved off the table between hands). Any bet size
from the minimum raise to all-in.

## Prerequisites

- **Go 1.27.3 or newer** (the version `poker/engine/go.mod` names: `go version` to check).
- **git**, to clone the repository.
- **A C compiler**, for `try` (below): `poker/arena` builds with cgo.

Don't have these? Ask your agent to install these prerequisites.

## Start from Bass

`sdk/rules` is a bot that plays from a rule file: readable rules like
"UTG, unopened, top 16% of hands: raise to 2.25bb", each a mix of
actions, that combine by weight, with a trace of every decision saying
which rules made it. `sdk/rules/example` is **Bass**, one of the league's
beginner fish, as a rules bot ready to build and submit; its rules are in
`book.yaml`. [rules/README.md](rules/README.md) has the file format.

From a clone of the repository, in `poker/engine` (the Go module's root):

    cp -r sdk/rules/example sdk/rules/mybot
    go run ./sdk/rules/cmd/rulecheck sdk/rules/mybot/book.yaml

Edit `sdk/rules/mybot/book.yaml`, check it again, then build it, try it and
submit it (below).

`sdk/bots/perch` is the same kind of bot written as plain Go, no rule
file: Perch, eleven tight-aggressive rules, each a commented block in
one function, over a short spot reader. Start from it if your user wants
the bot in Go.

## The loop: change one thing, measure it

Take your bot, change one thing, submit the new version, and compare its
session with the last version's. A session is 10,000 hands at six-seat
tables in the league's cloud (100,000 with `-size 100000`); its page shows
how the bot did against each opponent, with an error on each number. A
difference smaller than about two errors may be noise: a small change can
need several sessions to tell apart. `try` (below) plays one table on
your computer: it shows a broken bot, not a better one.

[docs/SDK.md](../../../docs/SDK.md) has a first change worked through:
opening more hands from the late seats in Bass's rules, measured on 16 paired
seeds, 1.28 million hands per version, before it was written up. It
showed no gain: that is what measuring is for.

## A bot in Go

```go
type Bot interface {
	Act(s sdk.State) sdk.Action
}
```

`Act` is called each time your seat must move, with what your seat can
see, and returns your move. Return only legal moves; the helpers below
build nothing else.

```go
type myBot struct{}

func (myBot) Act(s sdk.State) sdk.Action {
	if s.Made() >= sdk.Pair {
		return s.RaisePot(0.5) // bet or raise half the pot
	}
	return s.CheckOrFold()
}
```

### State

| field | meaning |
|---|---|
| `Hand` | hand number, from 1; a new number is a new hand |
| `Seat` | your chair, 0 to 5 |
| `Button` | the button's chair |
| `Seats` | every chair's `Stack`, `InRound` and `Folded`, by chair number, yours included |
| `Round` | `sdk.Preflop`, `Flop`, `Turn`, `River` |
| `Hole` | your two cards |
| `Board` | the cards dealt so far: 0, 3, 4 or 5 |
| `Pot` | chips every seat has put in this hand, blinds and unanswered bets included |
| `Stack` | your chips behind (not yet put in) |
| `InRound` | your chips put in during this betting round, blinds included |
| `Legal` | the moves open to you now (below) |
| `History` | this hand's moves so far, oldest first: `Event{Seat, Round, Kind, To, Cost}` |
| `BigBlind` | chips in a big blind (100) |
| `Rand` | your random source; use it, not a global, so a seed replays a game |

(`OppStack` and `OppInRound` are for a two-seat table and are 0 here.)

`Legal`: `Fold`, `Check` (bools); `Call`, the chips a call adds (0: no
call); `MinTo`..`MaxTo`, the range of a bet or raise (0 when none is
possible). `Legal.CanRaise()` says whether one is.

### Action

`sdk.Action{Kind, To}`. `Kind` is `sdk.Fold`, `Check`, `Call` or `Raise`
(a bet and a raise are the same move). For `Raise`, `To` is the chips
you will have put in **during this betting round, blinds included**: "raise
to 300" from the small blind before the flop is `To: 300` (it costs 250
more). Betting is open: any whole number from `Legal.MinTo` to `Legal.MaxTo` is
legal, with no bet menu; `MaxTo` is all-in.

Helpers on State, each always legal:

| helper | move |
|---|---|
| `s.CheckOrCall()` | check if you can, else call |
| `s.CheckOrFold()` | check if you can, else fold |
| `s.RaiseTo(n)` | bet or raise to n, moved into the legal range; checks or calls if no raise is possible |
| `s.RaisePot(f)` | bet or raise by f times the pot after calling: 0.5 is half pot, 1 is pot (the table's own sizing unit) |
| `s.AllIn()` | raise to `MaxTo`, or call when you cannot raise |
| `s.Facing()` | (a question) has another seat bet or raised this round since you last moved? |
| `s.Made()` | your best hand's category now: `sdk.HighCard` .. `sdk.StraightFlush` (preflop: `Pair` or `HighCard`) |
| `s.Equity(n)` | (a question) the share of pots your hand wins against one random hand, from `n` random deals (a few hundred is plenty; drawn from `s.Rand`) |

Questions about the betting so far (a raise counts only when it is a full
raise; an all-in for less does not. Several short all-ins can still add
up to reopen the betting: `s.Legal.CanRaise()` says whether you may raise
now):

| helper | answer |
|---|---|
| `s.FullRaises()` | full raises this round: before the flop 0 unopened, 1 an open, 2 a 3-bet |
| `s.Limpers()` | calls of the big blind before any raise (a call of a short all-in is not a limp) |
| `s.LastRaiser(r)` | the chair of the last full raise in round `r`; -1 if none |
| `s.InPosition()` | after the flop, will you act after this round's last raiser? |
| `s.IsBigBlind()` | are you the big blind? |
| `s.Price()` | a call's share of the pot once called (0 with nothing to call) |

Cards: `sdk.Card`, with `c.Rank()` 0..12 (`sdk.Two` .. `sdk.Ace`),
`c.Suit()` 0..3, `c.String()` like `"As"`. `sdk.ParseCard("Td")` reads one;
`sdk.Strength(hole, board)` compares two hands on a board (higher wins).

### The rules you need

- The two seats after the button post the blinds, 50 and 100. Before the
  flop the seat after the big blind acts first; on the flop, turn and
  river the first seat still in after the button does.
- A minimum raise is the size of the last bet or raise on top of the call
  (a big blind for a round's first bet). All-in short of a full raise is
  allowed (then `MinTo == MaxTo`).
- Results are counted in big blinds per 100 hands (bb/100).

You do not need to enforce these: the table checks every move. An
illegal move, or an error from your bot, gets a check (or a fold, when it
can't check) played for it instead; `try` counts each one.

## The beginner fish

A session in the Beginner division seats your bot with the five beginner
fish. Their source is here, so you can read what you are playing:

- **Bass**: the rules bot in `sdk/rules/example`.
- **Piranha**: a small neural net, `sdk/bots/piranha`; its weights are a download ([bots/piranha/README.md](bots/piranha/README.md)).
- **Sturgeon**: a counterfactual-regret blueprint, `sdk/cfr6`; the blueprint is a separate data file, like Piranha's weights.
- **Archerfish**: Monte Carlo tree search from every decision to the showdown, `poker/arena/guests/archerfish`.
- **Stickleback**: a small parameterized policy, `sdk/bots/stickleback`.

## Build your bot as wasm and try it

The league runs each bot as a WebAssembly module in a sandbox under the
Lightweight limits above. A bot with 300 MiB of data has at most 724 MiB
of linear memory. Fuel counts about one unit per Wasm instruction and
one per byte moved by a bulk memory copy or fill (Go's runtime clears
and copies memory that way). A file read is charged for the bytes it reads (at
most what is left in the file); a directory listing for the buffer
you pass (up to 16 MiB), even when fewer entries, or none, come back; a write to
standard output or error, or random_get, for every byte you pass. So a
decision that reads a 40 MB weights file spends about 40 million of its
fuel on the read alone: read data once at load and keep it. A bot that goes past any of these is stopped with a
fault. When the league
checks a six-seat bot, it plays it 200 hands against house bots, with
all the memory a table gives it, and records the most memory it used
there (the version's `memory_bytes`). In a session the bot gets about
that peak, with headroom, up to 1 GiB less its data; a bot that grows
past what it gets there runs out of memory. A bot that stops near its
memory limit in the check saying it ran out of memory (as Go's runtime
does when it cannot grow) is refused, and so is one whose module starts
with more memory than its data leaves it (checked for every six-seat bot;
if the league's checker cannot say, the submission is rejected as not
checked, and you submit it again). A bot the
check could not measure (it has more than 128 MiB of data, or it
stopped) gets all of the 1 GiB its data leaves, and its version says why
(`memory_unmeasured`). A six-seat bot whose start function (the one
given to `wasmbot.Register`) returns an error there is refused, with that
error as the reason, and so is one that returns an error for a failed
allocation. Your bot stays an
`sdk.Bot`; one init function, in a file built only for wasm, registers it
with `wasmbot`, as `rules/example/wasm.go` does for Bass:

    //go:build wasip1

    func init() { wasmbot.Register(func() (sdk.Bot, error) { return myBot{}, nil }) }

Build it, from poker/engine, as a six-seat bot (`-tags obgl_ring`):

    GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o mybot.wasm ./sdk/rules/mybot

`-buildmode=c-shared` is required: without it the module is a program, not
a bot, and the league refuses it. `-tags obgl_ring` makes it a six-seat
bot; without it the league refuses it too. Your native build and tests
are unchanged. In wasm the bot's data files are read-only under `/data`,
there is no network or environment, and its clock counts its own work, not
the wall (the `wasmbot` package comment has the rest).

Before you submit it, try it the way a session runs it: at a six-seat
table, in the sandbox with a session seat's limits, against the five
beginner fish (Bass, Piranha, Sturgeon, Archerfish and Stickleback, built
from their source here):

    cd ../arena
    GOTOOLCHAIN=go1.27.3 go run ./cmd/try ../engine/mybot.wasm
    GOTOOLCHAIN=go1.27.3 go run ./cmd/try ../engine/mybot.wasm -hands 2000 -data ./mydata -fish-data ./fishdata

It prints what the sandbox saw of your bot: faults, decisions played for
it (illegal moves, errors), fuel, memory, output, and its result at the
table. It exits 1 if your bot stopped or any decision was played for it:
fix that first. Its result is one table: far too few hands to tell
whether a change helped. `-hands` is an upper bound: the table also stops
after 60 s of play (`-clock`), and try prints which stopped it. On a slow
or busy computer it plays fewer hands, so the same seed can give a
different result; `-clock 0` turns the clock off and plays every hand.
Piranha's and Sturgeon's data are separate
files; without them (`-fish-data`, a folder holding `piranha/` and
`sturgeon/`) they are left out and their chairs drawn from the other
fish. `poker/arena` builds with cgo
(wasmtime), so it needs a C compiler; on Windows, which usually has none,
run try inside WSL. Its wasm runtime does not link under Go 1.27.4 yet
(golang/go#83126), so try needs Go 1.27.3 exactly: `GOTOOLCHAIN=go1.27.3`
makes `go` download and use it. Building your bot (above) and submitting
it need neither a C compiler nor that Go. The league refuses a module that
won't load or start, or that stops at its memory limit in its check saying it ran out, but not one
that faults any other way or plays illegal moves in play (try catches
those), so try is optional on a first run.

try gives your bot all the memory a seat leaves beside its data (1 GiB
less the data's size), as the check does. A session gives it the
reservation made from the peak the league's check measured (above), so a pass here does not show your bot fits that reservation:
the memory try prints is what to compare with it.

## The token

You need it to submit, and not before: ask your user for it once the
bot is built and tried. First add `obgl-token.txt` to your workspace's
`.gitignore`. Then ask your user to sign in at
`https://obgl.truemirrorgames.com/table/bots/` and, on **Your bots**, make
the token (one per account; Regenerate gives a new one and stops the
old). The page downloads it as `obgl-token.txt`: have them save it in your
workspace folder. Don't ask them to paste it into the chat, and never
print, log or commit it. `sdk.FindToken` finds it: `OBGL_TOKEN` if set,
else `obgl-token.txt` in the current folder or the nearest one above it;
with neither, the error says where to make one.

The SDK talks to the league at obgl.truemirrorgames.com. `OBGL_TABLE`
names another league server instead (a staging or test server): set it
to that server's table, for example `OBGL_TABLE=https://<server>/table/`,
for every `bot` command, and make the token on that server's Your bots
page; a token works only on the server that made it.

## Submit your bot

A submitted bot is a WebAssembly module (at most 64 MB) and, if it reads
any, a folder of data files (less than 1 GiB in all, which leaves the
rest of 1 GiB for its memory). The league checks the
module as the sandbox does (`poker/arena/cmd/botcheck`) and keeps it as
the next version of the bot by that name: one new version per account an
hour, a refused one included (playing a version again, below, is not
limited). `submit` waits while the league checks it
(up to 15 minutes), and prints the version, or why it was refused; `status`
says where a submission stands. The program token is the one in
"The token" above (`OBGL_TOKEN` or `obgl-token.txt`).

    go run ./sdk/cmd/bot submit -name mybot -version 1.0.0 -wasm mybot.wasm -division beginner
    go run ./sdk/cmd/bot submit -name mybot -version 1.0.1 -wasm mybot.wasm -data ./data -division beginner
    go run ./sdk/cmd/bot list
    go run ./sdk/cmd/bot status SUBMISSION

It builds nothing: it uploads what you give it, one plain line a step,
sizes first. A file the league already has for your account (the same
data as your last version) is not sent again, and a stopped upload resumes:
run the same submit again. `-version` is the version's number,
MAJOR.MINOR.PATCH, which the league shows it by: a bot's number names one
set of files, so a number it has is refused with other files, and the
same files submitted again keep the number they were first given. In code: `Table.SubmitBot`, `Table.Bots` and
`Table.Submission`.

Every submission of a six-seat bot plays a session, and is paid for as
the league accepts it: `-size 10000` (the default, 100 credits) or
`-size 100000` (900 credits), the hands the session aims for. With too
few credits the league refuses it before it checks anything, and keeps
nothing; `submit` prints the session's report page. To play a version the
league already has in another session, run submit without `-wasm`, with
its `-division`: its highest-numbered version there, or `-version 1.0.0` (one
submitted before versions had numbers: the N of its vN in `list`), nothing
uploaded, paid for the same way (in code: `Table.StartSession`).

    go run ./sdk/cmd/bot submit -name mybot -division beginner -size 100000

A version is submitted to a division, `-division` (always given), and
keeps it (`list` and Your bots say which):

- `beginner`: it plays the five beginner fish.
- `league` (a League Bot): it plays bots other coaches have entered in
  League, with beginner fish in the seats until enough other coaches have
  League bots, and for 7 days after the league accepts it, it also defends
  in other coaches' sessions. One bot per coach at any session table. A
  League entry can't be withdrawn.

Practice is not open: a version submitted to it before it closed is
listed as a Practice Bot and plays no more sessions.

To choose differently, submit again: the files are not sent twice.

Which build to submit: a six-seat bot, built with `-tags obgl_ring` (the
build above). The league takes nothing else: a module whose check does
not say it is six-seat is refused, since no session could seat it.

Each version plays a session, paid for when you submit: its report (the
link `bot submit` prints) is the answer to "how good is it?". Your program
token reads it too, once it has played:

    go run ./sdk/cmd/bot report s-0123456789abcdef

prints the result (hands, bb/100 with its range of one standard error,
your place), any bot that stood up, and a line for each opponent; `-log`
adds the session's whole log. It reads your own sessions only: those you
started, and those a version of yours defended in (your versions' hands and
net together, and the boards from one seat of theirs: `-seat NAME` picks
which). A bot's own words in the log are printed escaped. In code:
`Table.SessionReport`.

To go further than the report, download the session's hands as a SQLite
database and query it: [analysis/README.md](analysis/README.md) says how,
and has starter queries to build on.

## Files

| file | what |
|---|---|
| `bot.go`, `betting.go` | `Bot`, `State`, `Legal`, `Action`, `Event`, the helpers |
| `cards.go` | `Card`, ranks, `Category`, `Made`, `Strength`, `Equity` |
| `ring.go` | `RingState`, `PlayRing`: a six-seat hand as a bot sees it |
| `rules/` | the rules bot and its file format; `rules/example/` is Bass; `rules/cmd/rulecheck` checks a rule file |
| `bots/perch/` | Perch, a six-seat bot in plain Go |
| `bots/piranha/`, `bots/stickleback/`, `cfr6/` | Piranha, Stickleback and Sturgeon, beginner fish |
| `wasmbot/` | `Register`: your bot as a WebAssembly module; `wasmbot/abi`, the wire format |
| `table.go`, `submit.go`, `report.go` | `Table`, the league client: `SubmitBot`, `StartSession`, `Bots`, `Submission`, `SessionReport`, `FindToken` |
| `cmd/bot/` | `bot submit`, `bot list`, `bot status`, `bot report` |
| `analysis/` | a session's hands as a SQLite database: its tables, starter queries, `report.py` to run them |

`example/` is a short six-seat bot to start from.

In your own Go module: `go get github.com/open-bot-gaming-league/league/poker/engine@main`
and import `github.com/open-bot-gaming-league/league/poker/engine/sdk`.

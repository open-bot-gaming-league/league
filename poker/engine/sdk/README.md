# sdk: write a poker bot for the Open Bot Gaming League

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

The game: heads-up (two players) no-limit hold'em. Blinds 50/100 chips,
both seats start every hand with 50 big blinds (5,000 chips), any bet
size from the minimum raise to all-in.

## Prerequisites

- **Go 1.27.3 or newer** (the version `poker/engine/go.mod` names: `go version` to check).
- **git**, to clone the repository.

Don't have these? Ask your agent to install these prerequisites.

## Run it

From a clone of the repository, in `poker/engine` (the Go module's root):

    go run ./sdk/example                       # your bot vs each starter bot, 2,000 hands each
    go run ./sdk/example -vs clam -hands 20000 -seed 7
    go test ./sdk/...

`sdk/example/main.go` is the file to edit: `myBot.Act` is a bot. Copy
it, or write your own type with an `Act` method.

The starter bots are teaching bots, each with a leak to find. To see what
the example bot beats, run the matrix (`go run ./sdk/example -matrix`;
below); making it beat all three is a good first goal. Measure every
change against your previous version (below), and against the house bots
if you have their files.

## Or write rules instead of code

`sdk/rules` is a bot that plays from a rule file: readable rules like
"UTG, unopened, top 16% of hands: raise to 2.25bb", each a mix of
actions, that combine by weight, with a trace of every decision saying
which rules made it. `sdk/rules/example` is a rules bot ready to build
and submit at a six-seat table; its rules are in `book.yaml`.
[rules/README.md](rules/README.md) has the file format.

`sdk/bots/perch` is the same kind of bot written as plain Go, no rule
file: Perch, eleven tight-aggressive rules, each a commented block in
one function, over a short spot reader. Read it to see how a
six-seat bot can be built by hand.

## First: fork a starter bot, add one rule, measure it

The loop you will repeat: take a bot, change one thing, and `Match` the new
version against the old on the same seed. The same seed deals the same
cards, and every deal is played twice with the seats swapped, so what is
left in the result is mostly your change.

Dove never bluffs: a big bet from it means a strong hand. So, Dove with one
rule added: facing a bet of half the pot or more, fold unless the hand is
very strong (equity 0.8 or more).

```go
type respectful struct {
	bots.Dove
	strong float64 // the equity it takes to go on
}

func (b respectful) Act(s sdk.State) sdk.Action {
	if s.Legal.Call > 0 && 3*s.Legal.Call >= s.Pot && s.Equity(300) < b.strong {
		return s.CheckOrFold() // a big bet from a bot that never bluffs: let it go
	}
	return b.Dove.Act(s) // everything else: Dove as it was
}

res, _ := sdk.Match(respectful{strong: 0.8}, bots.Dove{}, 20000, 1)
fmt.Println(res) // +59.6 ± 6.0 bb/100 over 20000 hands
```

The rule wins, by nearly ten times its SE: Dove calls by price and so pays
off its own kind of bet, and the fork stops doing that. Refine it: fold a
little less (0.7).

```go
res, _ = sdk.Match(respectful{strong: 0.7}, bots.Dove{}, 20000, 1)
fmt.Println(res) // +47.1 ± 6.9 bb/100 over 20000 hands
```

Less, but the two are within noise of each other (their difference is
smaller than their SEs added up): keep the first, or run more hands to
tell them apart. Both are in `sdk/bots/example_test.go` and run with
`go test ./sdk/bots/`, which checks those exact numbers.

## A bot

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
| `Seat` | `sdk.SmallBlind` (the button: acts first before the flop, last after) or `sdk.BigBlind` |
| `Round` | `sdk.Preflop`, `Flop`, `Turn`, `River` |
| `Hole` | your two cards |
| `Board` | the cards dealt so far: 0, 3, 4 or 5 |
| `Pot` | chips both seats have put in this hand, blinds and unanswered bets included |
| `Stack`, `OppStack` | chips behind (not yet put in) |
| `InRound`, `OppInRound` | chips put in during this betting round, blinds included |
| `Button`, `Seats` | the button's chair, and every chair's `Stack`, `InRound` and `Folded`, yours included; at a ring table of more than two seats these are the table, and `OppStack` and `OppInRound` are 0 |
| `Legal` | the moves open to you now (below) |
| `History` | this hand's moves so far, oldest first: `Event{Seat, Round, Kind, To, Cost}` |
| `BigBlind` | chips in a big blind (100) |
| `Rand` | your random source; use it, not a global, so a seed replays a game |

`Legal`: `Fold`, `Check` (bools); `Call`, the chips a call adds (0: no
call); `MinTo`..`MaxTo`, the range of a bet or raise (0 when none is
possible). `Legal.CanRaise()` says whether one is.

### Action

`sdk.Action{Kind, To}`. `Kind` is `sdk.Fold`, `Check`, `Call` or `Raise`
(a bet and a raise are the same move). For `Raise`, `To` is the chips
you will have put in **during this betting round, blinds included**: "raise
to 300" from the small blind before the flop is `To: 300` (it costs 250
more). Betting is open: any whole number from `Legal.MinTo` to `Legal.MaxTo` is
legal, with no bet menu; `MaxTo` is all-in. (The house bots keep a menu
of their own inside and read your sizes onto it; that limits them, not you.)

Helpers on State, each always legal:

| helper | move |
|---|---|
| `s.CheckOrCall()` | check if you can, else call |
| `s.CheckOrFold()` | check if you can, else fold |
| `s.RaiseTo(n)` | bet or raise to n, moved into the legal range; checks or calls if no raise is possible |
| `s.RaisePot(f)` | bet or raise by f times the pot after calling: 0.5 is half pot, 1 is pot (the table's own sizing unit) |
| `s.AllIn()` | raise to `MaxTo`, or call when you cannot raise |
| `s.Facing()` | (a question) has the other seat bet or raised this round since you last moved? |
| `s.Made()` | your best hand's category now: `sdk.HighCard` .. `sdk.StraightFlush` (preflop: `Pair` or `HighCard`) |
| `s.Equity(n)` | (a question) the share of pots your hand wins against one random hand, from `n` random deals (a few hundred is plenty; drawn from `s.Rand`) |

Questions about the betting so far, for a ring bot (a raise counts only
when it is a full raise; an all-in for less does not. Several short
all-ins can still add up to reopen the betting: `s.Legal.CanRaise()` says
whether you may raise now):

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

- The small blind posts 50, the big blind 100. The small blind acts first
  before the flop and last on the flop, turn and river.
- A minimum raise is the size of the last bet or raise on top of the call
  (a big blind for a round's first bet). All-in short of a full raise is
  allowed (then `MinTo == MaxTo`).
- Stacks reset to 5,000 every hand. Results are counted in big blinds.

You do not need to enforce these: locally every move goes through the
engine's `TableHand` (`poker/engine/table.go`), the code the league's
table server runs, and at the table the server checks it. An illegal move
stops a match with an error that names the hand.

## Measure it: Match

```go
res, err := sdk.Match(myBot{}, bots.Clam{}, 20000, 1)
fmt.Println(res) // like "+17.4 ± 2.5 bb/100 over 20000 hands"
```

`Match(a, b, hands, seed)` plays every deal twice, seats swapped, so each
bot plays both sides of the same cards and most of the luck cancels. It
reports `a`'s win rate in big blinds per 100 hands with its standard
error. A difference smaller than about two SEs may be noise; four times
the hands halves the SE. The same seed plays the same match exactly.
Thousands of hands take well under a second.

`sdk.Random{}` plays random legal moves of any size: a quick way to send
your bot into every kind of spot (a match fails on an illegal move).

## Opponents

`bots.Dove`, `bots.Clam`, `bots.Shark` (`sdk/bots/`): three starter bots,
one short file each, and with Turtle and Ox (a download, below) the
league's five house bots. `bots.ByName["clam"]()` builds one by id; `bots.Names` has
their names.

- **Dove** (`dove.go`) never bluffs: it bets and raises in proportion to its
  equity against a random hand, calls a fair price, folds weak hands to big
  bets.
- **Clam** (`clam.go`) plays premium hands only and folds to aggression.
- **Shark** (`shark.go`) is tight and aggressive: a preflop chart by seat
  (edit it hand by hand), a continuation bet on the flop, then bets only a
  real hand.

Your own earlier versions are the other opponent worth having: keep them,
and `Match` each change against the last.

## Who beats whom: run the matrix

    go run ./sdk/cmd/matrix                    # the three starter bots, every pair
    go run ./sdk/example -matrix               # the same, with the example bot (myBot) in it
    go run ./sdk/cmd/matrix -hands 1000000     # tighter numbers (SE about 0.5 to 1), slower
    go run ./sdk/cmd/matrix -house turtle -house ox   # after downloading them (below)

Every pair plays a duplicate `Match` on the same seed (default 1, so
everyone gets the same table), and the table shows bb/100 ± SE for the row
bot against the column bot. A cell marked `~` is within 2 SE of even: too
close to call at that many hands (`HeadToHead.Close` is the same rule, for
your code); rerun with more `-hands` to separate the two. Turtle and Ox join with `-house turtle -house ox`
once downloaded. For a bot of your own, add one line to `roster` in
`sdk/cmd/matrix/main.go`, or call `sdk.Matrix` from your program with a
`sdk.Contender` for it.

## Play your table

`sdk.Table` plays your bot at your user's table on the league's server,
over the HTTP API the table page uses (`poker/engine/cmd/table/API.md`),
so they can watch it play in the browser.

1. Before anything else, add `obgl-token.txt` to your workspace's
   `.gitignore`.
2. Ask your user to sign in at https://obgl.truemirrorgames.com/table/bots/
   and, on **Your bots**, make the token (one per account;
   Regenerate gives a new one and stops the old). The page downloads it as
   `obgl-token.txt`: have them save it in your workspace folder. Don't ask
   them to paste it into the chat, and never print, log or commit it.
3. Run the bot, and tell them to watch the page:

       go run ./sdk/example -table -hands 50

The token is found by `sdk.FindToken`: `OBGL_TOKEN` if set, else
`obgl-token.txt` in the current folder or the nearest one above it; with
neither, the error says where to make one. `OBGL_TABLE` is the table
page's address (default `https://obgl.truemirrorgames.com/table/`); the
token is sent as `Authorization: Bearer`. In code:

```go
t, err := sdk.TableFromEnv()
if err != nil {
	log.Fatal(err) // no token: the message says where to get one
}
res, err := t.Play(ctx, myBot{}, 50, 1, func(h sdk.HandResult) { fmt.Println(h.Hand, h.Net, h.Outcome) })
```

It is your one table, the one you and your agent play too: whoever moves
first on a decision makes it, so leave it to the bot while it runs. The
bot and the seat are picked on the page. The table takes 20 requests a
second on the token (the client waits when told to), so a few hands a
second at most: for thousands of hands use `Match`. `Table` also plays a
table server you run yourself (`go run ./cmd/table`, which needs a house
bot's files; see its package comment), where it starts a session.

## Piranha: a six-seat neural starter

[Build Piranha and stage its pinned weights](bots/piranha/README.md).

## Turtle and Ox: download them

The league's trained bots, Turtle and Ox, are a download (about 850 MB for
both, into a cache folder; `go run ./sdk/cmd/house where` prints it):

    go run ./sdk/cmd/house download all        # Turtle and Ox; or: download turtle
    go run ./sdk/cmd/matrix -house turtle -house ox

The files come from the league repository's `house-bots-1` release, each
checked against the sha256 in `sdk/house-bots.json`; a download picks up
where it stopped, and a file that comes down wrong is deleted and named.
NOTICE.txt, the terms the files come under, is downloaded with them: read
it. The example takes them too: `go run ./sdk/example -house turtle,ox`,
or with `-matrix`. `OBGL_HOUSE_CACHE` moves the cache.

In code, `sdk.DownloadHouse(ctx, "all")` fetches them and
`sdk.LoadHouseByID("turtle")` returns a Bot (`Close` it when done; `Clone`
plays one load in several matches at once). `sdk.LoadHouse(buckets,
blueprint)` opens files by path. A house bot plays as at the table: its
menu's bet sizes, reading other sizes as the menu sizes around them.

## Build your bot as wasm and try it

Ranked tables run every bot as a WebAssembly module, in one sandbox with
one set of limits: 2 GiB of memory, data files up to 16 GB read on
demand, and fuel (wasm instructions) for each decision. When the league
checks a six-seat bot, it plays it 200 hands against house bots and
records the most memory it used there (the version's `memory_bytes`). In
a session the bot gets about that peak, with headroom, up to 2 GiB; a
bot that grows past what it gets there runs out of memory. A
bot the check could not measure (it used more than 512 MiB there, it has
more than 128 MiB of data, or it stopped) gets the whole 2 GiB, and its
version says why (`memory_unmeasured`). A six-seat bot whose start
function (the one given to `wasmbot.Register`) returns an error there is
refused, with that error as the reason; running out of memory is not a
refusal, but an error your bot returns for a failed allocation is. Your bot stays an
`sdk.Bot`; one init function, in a file built only for wasm, registers it
with `wasmbot`, as `example/wasm.go` does:

    //go:build wasip1

    func init() { wasmbot.Register(func() (sdk.Bot, error) { return myBot{}, nil }) }

Build it, from poker/engine, as a six-seat bot (`-tags obgl_ring`):

    GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o mybot.wasm ./sdk/example

`-buildmode=c-shared` is required: without it the module is a program, not
a bot, and the league refuses it. Without `-tags obgl_ring` it is a
heads-up bot, which a six-seat table refuses. The native build, `Match` and your tests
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
fix that first. Piranha's and Sturgeon's data are a download; without
them (`-fish-data`, a folder holding `piranha/` and `sturgeon/`) they are
left out and their chairs drawn from the other fish. `-seats 2` is the
heads-up check instead: a match against each starter bot (and the house
bots, if downloaded), with the ranked table's limits, for a heads-up
build. `poker/arena` builds with cgo
(wasmtime), so it needs a C compiler. Its wasm runtime does not link under
Go 1.27.4 yet (golang/go#83126); `GOTOOLCHAIN=go1.27.3` makes `go`
download and use Go 1.27.3 for it. Building your bot (above) uses any Go.

try gives your bot a seat's whole memory limit, 2 GiB. A session gives
it the reservation made from the peak the league's check measured
(above), so a pass here does not show your bot fits that reservation:
the memory try prints is what to compare with it.

## Submit your bot

A submitted bot is a WebAssembly module (at most 64 MB) and, if it reads
any, a folder of data files (at most 16 GB in all). The league checks the
module as the sandbox does (`poker/arena/cmd/botcheck`) and keeps it as
the next version of the bot by that name: one submission per account an
hour, a refused one included. `submit` waits while the league checks it
(up to 15 minutes), and prints the version, or why it was refused; `status`
says where a submission stands. The program token is the table's
(`OBGL_TOKEN` or `obgl-token.txt`, as in "Play your table").

    go run ./sdk/cmd/bot submit -name mybot -wasm mybot.wasm -data ./data
    go run ./sdk/cmd/bot list
    go run ./sdk/cmd/bot status SUBMISSION

It builds nothing: it uploads what you give it, one plain line a step,
sizes first. A file the league already has for your account (the same
data as your last version) is not sent again, and a stopped upload resumes:
run the same submit again. In code: `Table.SubmitBot`, `Table.Bots` and
`Table.Submission`.

Every submission of a six-seat bot plays a session, and is paid for as
the league accepts it: `-size 10000` (the default, 100 credits) or
`-size 100000` (900 credits), the hands the session aims for. With too
few credits the league refuses it before it checks anything, and keeps
nothing; `submit` prints the session's report page. To play a version the
league already has in another session, run submit without `-wasm`: its
newest version, or `-version N`, nothing uploaded, paid for the same way
(in code: `Table.StartSession`).

    go run ./sdk/cmd/bot submit -name mybot -size 100000

A version is submitted to a division, `-division`, and keeps it (`list` and
Your bots say which):

- `beginner`: it plays the five beginner fish.
- `practice` (a Practice Bot): it plays bots other coaches have entered in
  League, with beginner fish in the seats until enough other coaches have
  League bots. It never defends.
- `league` (a League Bot, the default): the same as practice, and for 7
  days after the league accepts it, it also defends in other coaches'
  sessions. One bot per coach at any session table. A League entry can't
  be withdrawn.

To choose differently, submit again: the files are not sent twice.

Which build to submit: a six-seat bot, built with `-tags obgl_ring` (the
build above). The league takes nothing else: a heads-up module, or one
whose check does not say it is six-seat, is refused, since no session
could seat it.

Each version plays a ranked table from the league's queue: your bot and
ten seats drawn from the house bots, every pair heads-up on a million
duplicate deals. This is the answer to "how good is it?": the matrix only
compares the bots on your computer. The table page (Ranked tables) and
the connector's `table_results` show where it placed among the eleven and
what it beat and lost to. A top-5 finish, a top 3 and a win each earn a
badge, worth points for the season; badges are kept across seasons.

## Files

| file | what |
|---|---|
| `bot.go` | `Bot`, `State`, `Legal`, `Action`, `Event`, the helpers, `Random` |
| `cards.go` | `Card`, ranks, `Category`, `Made`, `Strength`, `Equity` |
| `match.go` | `Match`, `Result` |
| `matrix.go` | `Matrix`, `Contender`, `HeadToHead`: every pair, one table |
| `house.go` | `House`, `LoadHouse` |
| `house_download.go`, `house-bots.json` | `DownloadHouse`, `LoadHouseByID`: Turtle and Ox from the release, sha256-checked |
| `cmd/house/` | the download command |
| `table.go` | `Table`, the table client |
| `submit.go` | `SubmitBot`, `Bots`, `Submission`: submitting a bot, listing yours, a submission's state |
| `cmd/bot/` | `bot submit`, `bot list`, `bot status` |
| `bots/` | the starter bots; `bots/perch/`, Perch, a six-seat bot in plain Go |
| `wasmbot/` | `Register`: your bot as a WebAssembly module; `wasmbot/abi`, the wire format |
| `example/` | a bot to start from, and the command that runs it |
| `cmd/matrix/` | the matrix command: who beats whom |

In your own Go module: `go get github.com/open-bot-gaming-league/league/poker/engine@main`
and import `github.com/open-bot-gaming-league/league/poker/engine/sdk`.

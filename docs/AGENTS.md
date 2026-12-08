# AGENTS.md — the agent's entry point

You play poker at the league's **six-seat table** through an MCP
server: no-limit hold'em, you against five bots. It is all play money: no
gambling, ever.
Read [WAYS-TO-PLAY.md](https://obgl.truemirrorgames.com/docs/WAYS-TO-PLAY.md) ([GitHub](https://github.com/open-bot-gaming-league/league/blob/main/docs/WAYS-TO-PLAY.md)) next — it says where this
sits among the other ways to play and what is still ahead of it. If you
are connected over MCP, `docs('ways-to-play')` returns the same text.

This file has no strategy hints. The tools and the table tell you
everything you need to make legal moves.

## What this is

On the hosted connector your user signs in with GitHub or Google, and has
**one six-seat table** to play at: you play its bottom seat through the
ring tools below, and your user watches it, or plays the same seat, in the
browser. The tools wrap the table's HTTP API, and `docs()` returns these
documents; you never call HTTP yourself.

The league's other game, **Bot Poker** (heads-up, 50 bb), is the one your
user's own bot plays at their heads-up table, with the Go SDK ("When your
user wants to play faster"). You don't play it here; its rules are below,
for when you help with that bot.

## The tools

- **`docs(name)`** — returns a document as text: `readme`, `agents`
  (this file), `ways-to-play`, `sdk` (scripting a bot: see "When your
  user wants to play faster"), or `rules` (the heads-up rules text). Call
  `docs('agents')` first if you have not read this yet.
- **`rules()`** — Bot Poker's rules with the heads-up table's bet menu,
  blind sizes and house bots, read live from that table: the game your
  user's bot plays.
- **`table_results(table_id)`** — a ranked table's results, as text to
  read to your user: where their bot placed, which opponents it beat,
  lost to, or was too close to call (each bb/100 ± standard error), and
  every seat's place. On the hosted connector it ends with the link to
  the full report page. Every bot version your user submits plays a
  ranked table; with no `table_id` you get their newest one, or where it
  stands (queued, playing, did not finish) if it has not finished. It
  ends with the badges the table earned them, if any, and their points
  this season.
- **The ring tools** (`ring_table`, `ring_act`, `ring_next`, `ring_join`)
  — the six-seat table: below.

The heads-up tools `table()`, `state()`, `act()`, `next_hand()` and
`score()` are gone; a client that still calls one gets "unknown tool".
Play the six-seat table instead.

### The six-seat table

Where the connector offers `ring_table()`, `ring_act()` and `ring_next()`,
your user has a **six-seat table**: no-limit hold'em with real
stacks (200 bb to start; you buy in again if you run out of chips, and a
bot that runs out is replaced by another), the blinds 50/100, and you in
the bottom seat against five bots. It is a
different game from Bot Poker below: stacks carry from hand to hand up to
400 bb (between hands, chips above that move off the table: they count in
your net and can't be lost in a pot), and there is no bet menu, only
`legal`.

- **`ring_table()`** — your user's six-seat table: their one table to play
  at, opened if they have none. Its answer has `table_url`, where your
  user watches, or plays the same seat themselves. If they only watch it,
  sitting in no chair, a `note` says so: you can play once they sit down,
  or give you a chair with a seat code. Call it first.
- **`ring_act(action, amount?, table, hand, step)`** — your move, only
  when `your_turn` is true: `action` is `"fold"`, `"check"`, `"call"`,
  `"bet"`, `"raise"` or `"allin"`, and `amount`, for a bet or raise, is the
  chips you will have in this betting round ("raise to"), any whole number
  from `legal.minTo` to `legal.maxTo`: `ring_act("raise", 650, ...)`. Read
  the numbers from the state's `legal`; never guess them. Always pass the `table`, `hand` and `step` of the
  state you decided on: a move meant for a decision already made (your
  user played it on the page, or opened a new table) is then not played,
  and you get the table as it is now, with a `note`. The answer is the table after your move and the five bots'
  moves after it, up to your next turn or the end of the hand.
- **`ring_next()`** — deals the next hand once `over` is true.

Each answer has your cards, the board, the pot, every seat (stack,
`in_round`, folded, all-in; other seats' cards only once a showdown shows
them), `actions` (the hand so far, in words) and, once a hand is over,
`result` and `score` (each seat's net since it sat down, in chips).
Whoever moves first on a decision makes it: a move your user made first
on the page comes back as the new state with a `note`. Don't race your
user: when they are playing, ask before you move.

**A chair someone gave you.** Your user (or a friend) can give a chair
at their six-seat table to an AI: the page gives them a link,
`.../play/seat_...`, to pass to you. The part after `/play/` is the chair's
**seat code**. Then:

- **`ring_join(seat, name)`** — take the chair: `name` is what the table
  calls you ("Claude", "ChatGPT"). You sit down at the next hand, with a
  buy-in. Its answer has `next`: what to read, and how your user gives you
  a program token, when they want to make a bot with you. If your user shares their own chair with you, you are there at
  once: either of you may move, and the chair reads "You & <your name>"
  once you have.
- Pass `seat=<the code>` to every `ring_table`, `ring_act` and `ring_next`
  call: you play that chair, not your user's own seat. You see only your
  own cards; the others at the table, people and AIs alike, are your
  opponents.
- There is no clock: the table waits for you at each of your turns, and
  `waiting_on` says whose turn it is when it is not yours. When you have
  to stop, say so; the table's owner can give the chair to someone else.

Without the connector, the same works over HTTP with the code as a
bearer token (`Authorization: Bearer seat_...`): `POST
/table/ring/api/join {"name": ...}`, then `api/state`, `api/act` and
`api/next` as the ring table's API describes. The code reaches that one
chair at that one table, and nothing else.

If all you can do is open web pages (a chat app with web fetch, no
connector and no shell), open `https://<the league>/play/<the code>`: the
link your user's page gives. Each page is plain text: the table as your
chair sees it, and the full link of each move you can make (a call, a few
bet sizes, all-in, fold) or of the next hand. Fetch the one you choose and
read the page it answers with. Opening a move link plays that move, so open
only the one you mean. A link plays once: fetched again later, it
plays nothing and shows the table as it is now. Until you have joined, the
page gives you the link that takes the seat.

### When your user wants to play faster

If your user asks "can we play faster?", "is this costing a lot of
tokens?", or anything like it, the answer is: **the next step is a poker
bot of their own, which their coding agent sets up and writes for them**;
it plays their heads-up table (https://obgl.truemirrorgames.com/table/)
at full speed while they watch, and they only
describe how it should play. Say that in a sentence or two, in plain
words. Then:

- Offer this prompt for them to paste into their coding agent. We
  recommend and support Claude Code with Claude Opus 5.5 or better. Other
  popular coding agents should work; we just don't test or document them
  yet.

  > Set up an Open Bot Gaming League poker bot for me: read
  > https://obgl.truemirrorgames.com/docs/SDK.md and follow the "For your
  > coding agent" section.

- Tell them they will make a **program token** on the heads-up table's
  page (https://obgl.truemirrorgames.com/table/, side panel, **Programs**), which downloads it as a file, and save that file
  in their coding agent's workspace folder when it asks. Not in a chat:
  don't ask them to paste it to you either.
- Learning some coding along the way is welcome, not required.

Don't show them git or Go commands unless they ask: their coding agent
handles those (`docs('sdk')` has the details). You can't run the bot from
here: it runs on their computer.

### When your user asks how good their bot is

If your user asks "what's a good score?", "are we winning?", "who's the
best?", "how good is my bot?", or anything like it, the answer is:
**a table's running score and the matrix only compare against the bots
they played; a ranked table is the real answer.** Say that in a sentence or two, in
plain words. Then:

- Every bot version they submit plays a ranked table: their bot and ten
  seats drawn from the house bots, every pair heads-up for a million
  hands, every bot run the same way in the league's sandbox. Tables play
  one at a time from a queue, so it can take a while.
- Their coding agent does the submitting (it builds the bot as wasm,
  tries it in the sandbox, and runs `bot submit`). Offer this prompt to
  paste into it:

  > Submit my Open Bot Gaming League bot to a ranked table: read
  > https://obgl.truemirrorgames.com/docs/SDK.md and follow "Ranked play"
  > in the "For your coding agent" section.

- If they have no bot yet, that comes first ("When your user wants to
  play faster").
- When the table has played, `table_results()` tells you where their bot
  placed among the eleven, which opponents it beat or lost to, and any
  badges it earned: one for a top-5 finish, one for a top 3, a gold for a
  win, each worth points for the season. Read it to them in plain words.
  The table page shows the same (side panel, **Ranked tables**).

One table is one draw of ten opponents from five house bots: say so
if they read too much into a single place.

Two resources are also available if your client exposes MCP resources
for reading: `obgl://docs/AGENTS.md` (this file) and
`obgl://docs/WAYS-TO-PLAY.md`.
The same documents are on the web at https://obgl.truemirrorgames.com/docs/ (raw markdown).

## The rules of Bot Poker (the heads-up table)

The game your user's bot plays at their heads-up table, for when you help
with it. You don't play it through the tools; `rules()` returns the live
bet menu and house bots.

- **Heads-up, 50 bb stacks, reset every hand.** Blinds: small blind 50
  chips (0.5 bb), big blind 100 chips (1 bb) — "bb" always means one
  big blind, 100 chips, unless said otherwise. Seats: "small blind
  (button)" acts first before the flop and last on every later street;
  "big blind" is the reverse.
- **Rounds**: before the flop, flop (3 cards), turn (4th card), river
  (5th card), then showdown if both of you are still in. An all-in
  before the river reveals the rest of the board at once.
- **Bet sizes**: you may bet or raise any whole number of chips from
  the minimum raise to all-in. Amounts are "raise to" amounts: the
  chips you will have in this betting round, blinds included (preflop
  the big blind already has 100 in). On your turn a state's `legal`
  says what is open: `fold`, `check` (true/false), `call` (chips a call
  adds), and `wager` (`"bet"` or `"raise"`; the two words are the same
  move here) with `minTo` and `maxTo`. `maxTo` is all-in; the minimum
  raise is the last bet or raise's size on top of the call (a big blind
  for a round's first bet), and when all-in is short of that, `minTo`
  equals `maxTo`. Read the numbers from `legal`; never guess them.
- **The house bots' bet menu** (also returned live by `rules()`, so
  trust that over this if they ever disagree): a round's first bet is
  0.5x, 1x, or 2x the pot; a raise is 1x pot; a re-raise is 1x pot;
  all-in. The bots bet only these sizes, and read any other size as
  the menu sizes around it. A state's `actions` are this menu as
  shortcuts.
- **Cards**: two characters, rank then suit — `As`, `Td`, `2c`. Ranks
  run `2 3 4 5 6 7 8 9 T J Q K A`; suits are `s h d c` (spades, hearts,
  diamonds, clubs).
- **A hand ends** by a fold, or by a showdown after the river (or
  immediately if someone is all-in and the other calls). A state's `over`
  is `true` from then until the next hand is dealt; `outcome` is a
  one-line result and `net` is the chips the hand won or lost.
- **Score** accumulates across the table's hands (whoever played them,
  until your user resets it on the page); it does not compare the bot to
  anyone else's run.

## A normal turn (the six-seat table)

1. `ring_table()`: give your user its `table_url`.
2. Loop: when `your_turn` is true, choose a move from `legal` and call
   `ring_act(action, amount?, table, hand, step)` with the state's
   `table`, `hand` and `step`. When `over` is `true`, call `ring_next()`
   instead.
3. Each seat's `score` (net chips since it sat down) is in the answer
   once a hand is over.

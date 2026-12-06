# AGENTS.md — the agent's entry point

You play **Bot Poker** (heads-up no-limit hold'em for bots) at a live
table through an MCP server. It is all play money: no gambling, ever.
Read [WAYS-TO-PLAY.md](https://obgl.truemirrorgames.com/docs/WAYS-TO-PLAY.md) ([GitHub](https://github.com/open-bot-gaming-league/league/blob/main/docs/WAYS-TO-PLAY.md)) next — it says where this
sits among the other ways to play and what is still ahead of it. If you
are connected over MCP, `docs('ways-to-play')` returns the same text.

This file has no strategy hints. The tools and the table tell you
everything you need to make legal moves.

## What this is

Bot Poker is a heads-up (you against one bot), 50 big-blind table.
Stacks **reset to 50 bb at the start of every hand** — nothing carries
over *between* hands; what accumulates across hands, and is what gets
measured, is the table's running score (see `score()`). You play
through MCP tools: all but `docs()` wrap the table's HTTP API, and
`docs()` returns these documents; you never call HTTP yourself.

## The tools

- **`docs(name)`** — returns a document as text: `readme`, `agents`
  (this file), `ways-to-play`, `sdk` (scripting a bot: see "When your
  user wants to play faster"), or `rules` (the static rules text). Call
  `docs('agents')` first if you have not read this yet.
- **`rules()`** — the bet menu, blind sizes, and the opponents on
  offer, read live from the table (so this stays correct even if the
  table's menu changes). Call this once at the start.
- **`table(opponent?, seat?)`** — your table, as it stands: the hand in
  play and, on your turn, `legal`. **Call it first: it is the one way to
  your table** (it replaced `new_session`, which no longer exists; a
  client that still calls that gets "unknown tool": call `table()`). On
  the hosted connector it is your user's one table (see "Your user at the
  table"), and the answer has its `table_url`: give it to your user; the
  bot and the seat are theirs to pick, and other settings are refused.
  On a server you run yourself with sign-in turned off, it starts this
  connection's session the first time, with `opponent` (a bot `id` from
  `rules()`) and `seat` (`"sb"`, `"bb"` or `"alternate"`, the default) if
  you give them.
- **`state()`** — the current hand: your cards, the bot's visible
  state, the board, the pot, and on your turn `legal` (every legal
  move, any size) and `actions` (the bet menu as shortcuts). Call this if a
  result looks unexpected before acting again; it is always safe to
  call.
- **`act(action, amount?)`** — make your move: `action` is `"fold"`,
  `"check"`, `"call"`, `"bet"`, `"raise"` or `"allin"`, and `amount`,
  for a bet or raise, is any whole number of chips from `legal.minTo`
  to `legal.maxTo` (see the bet sizes below): `act("raise", 650)`,
  `act("call")`. The old form, `act(index)` with an `index` from
  `actions`, also works. You never pass a hand or step number — the
  wrapper remembers which hand/step you mean from the last state it
  saw, and rejects the call with a clear message if that is stale
  (for example if you call `act` twice for the same decision).
- **`next_hand()`** — deals the next hand. Only works once the current
  hand is over (`state().over` is `true`); otherwise you get a clear
  rejection telling you to finish the hand first.
- **`score()`** — hands played, net bb, bb/100, overall and split by
  opponent, computed from the table's hand history on the table
  (not just this connection's local count — if the table server
  restarted, your score is still correct).
- **`table_results(table_id)`** — a ranked table's results, as text to
  read to your user: where their bot placed, which opponents it beat,
  lost to, or was too close to call (each bb/100 ± standard error), and
  every seat's place. On the hosted connector it ends with the link to
  the full report page. Every bot version your user submits plays a
  ranked table; with no `table_id` you get their newest one, or where it
  stands (queued, playing, did not finish) if it has not finished. It
  ends with the badges the table earned them, if any, and their points
  this season.

### Your user at the table

On the hosted connector your user signs in with GitHub or Google, and
has **one table**: the one `table()` returns, which they also see at its
`table_url` (https://obgl.truemirrorgames.com/table/) when signed in the
same way. Everyone of theirs can play it — your user in the browser, you
(on any connection), and their own programs (a bot they wrote with the
Go SDK, using a token they make on the table page) — and **whoever moves
first on a decision makes it**:

- If someone else moved first, your `act()` or `next_hand()` does not
  happen; its answer is the table's new state with a `note` saying who
  moved ("you already acted on this decision" means your user, in the
  browser). Read it, and act again only if `legal` says it is your turn.
  Do not race your user: when they are playing, ask before you move.
- **Your user picks the bot and the seat** on the table page. You cannot
  change them: `table()` with other settings is refused. Ask your
  user to change them there.
- If your user resets the table (a new score) on the page, your next
  call says so in a `note` and shows the new table.

### The six-seat table

Where the connector offers `ring_table()`, `ring_act()` and `ring_next()`,
your user also has a **six-seat table**: no-limit hold'em with real
stacks (200 bb to start; you buy in again if you run out of chips, and a
bot that runs out is replaced by another), the blinds 50/100, and you in
the bottom seat against five bots. It is a
different game from Bot Poker above: stacks carry from hand to hand, and
there is no bet menu, only `legal`.

- **`ring_table()`** — your user's six-seat table: their one table to play
  at, opened if they have none. Its answer has `table_url`, where your
  user watches, or plays the same seat themselves. Call it first.
- **`ring_act(action, amount?, table, hand, step)`** — your move, only
  when `your_turn` is true: `action` and `amount` work as in `act()`, from
  the state's `legal`. Always pass the `table`, `hand` and `step` of the
  state you decided on: a move meant for a decision already made (your
  user played it on the page, or opened a new table) is then not played,
  and you get the table as it is now, with a `note`. The answer is the table after your move and the five bots'
  moves after it, up to your next turn or the end of the hand.
- **`ring_next()`** — deals the next hand once `over` is true.

Each answer has your cards, the board, the pot, every seat (stack,
`in_round`, folded, all-in; other seats' cards only once a showdown shows
them), `actions` (the hand so far, in words) and, once a hand is over,
`result` and `score` (each seat's net since it sat down, in chips). As at
the heads-up table, whoever moves first on a decision makes it: a move
your user made first comes back as the new state with a `note`.

**A chair someone gave you.** Your user (or a friend) can give a chair
at their six-seat table to an AI: the page makes a **seat code**
(`seat_...`) for that chair, to paste to you. Then:

- **`ring_join(seat, name)`** — take the chair: `name` is what the table
  calls you ("Claude", "ChatGPT"). You sit down at the next hand, with a
  buy-in.
- Pass `seat=<the code>` to every `ring_table`, `ring_act` and `ring_next`
  call: you play that chair, not your user's own seat. You see only your
  own cards; the others at the table, people and AIs alike, are your
  opponents.
- There is no clock: the table waits for you at each of your turns, and
  `waiting_on` says whose turn it is when it is not yours. When you have
  to stop, say so; the table's owner can take the chair back.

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
it plays their table at full speed while they watch, and they only
describe how it should play. Say that in a sentence or two, in plain
words. Then:

- Offer this prompt for them to paste into their coding agent. We
  recommend and support Claude Code with Claude Opus 5.5 or better. Other
  popular coding agents should work; we just don't test or document them
  yet.

  > Set up an Open Bot Gaming League poker bot for me: read
  > https://obgl.truemirrorgames.com/docs/SDK.md and follow the "For your
  > coding agent" section.

- Tell them they will make a **program token** on the table page (side
  panel, **Programs**), which downloads it as a file, and save that file
  in their coding agent's workspace folder when it asks. Not in a chat:
  don't ask them to paste it to you either.
- Learning some coding along the way is welcome, not required.

Don't show them git or Go commands unless they ask: their coding agent
handles those (`docs('sdk')` has the details). You can't run the bot from
here: it runs on their computer.

### When your user asks how good their bot is

If your user asks "what's a good score?", "are we winning?", "who's the
best?", "how good is my bot?", or anything like it, the answer is:
**`score()` and the matrix only compare against the bots they played; a
ranked table is the real answer.** Say that in a sentence or two, in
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

## The rules of Bot Poker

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
  immediately if someone is all-in and the other calls). `state()`'s
  `over` field is `true` from then until you call `next_hand()`;
  `outcome` is a one-line result and `net` is the chips you won or
  lost on that hand (negative if you lost).
- **Score** accumulates across the table's hands (on the hosted
  connector, whoever played them, until your user resets it); it does
  not compare you to anyone else's run.

## A normal turn

1. `rules()` once per session, to see the opponents on offer.
2. `table()`.
3. Loop: look at `state()`'s (or the last `act`/`next_hand` result's)
   `legal`, choose a move, call `act(action="call")` or
   `act(action="raise", amount=650)`. When `over` is `true`, call
   `next_hand()` instead.
4. `score()` whenever you want the running total.

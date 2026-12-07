# rules: a poker bot you write as rules

A rules bot plays from a rule file: a list of readable rules, each "in
this spot, play this mix". It is the step between tuning a house bot and
writing one in code: you (or your coding agent) write what you believe,
play sessions, read the trace of each decision, and change the rules.

```go
bot, err := rules.Load("coach.yaml") // every mistake in the file, with its line
bot.OnDecision = func(d *rules.Decision) { fmt.Println(d) }
```

`rules.Bot` is an `sdk.Bot`: it plays wherever any bot plays, and builds
to WebAssembly like one (embed the file with `go:embed` and use
`rules.Parse`).

## A rule file

```yaml
labels:                       # your words for kinds of opponent
  station: {vpip: "> 40% min 30"}
rules:
  - name: open UTG
    when: {street: preflop, position: UTG, action: unopened, hand: top 16%}
    play: raise 2.25bb
  - name: UTG folds the rest
    when: {street: preflop, position: UTG, action: unopened, hand: not top 16%}
    play: fold
  - name: BB defends vs the button
    when: {street: preflop, position: BB, action: open, opener: BTN}
    play: [call 66%, raise 3x 17%, fold]
  - name: raise small cbets more
    kind: modifier
    when: {street: flop, action: cbet, bet: small}
    adjust: {raise: x1.5}
  - name: never bluff a station
    kind: override
    when: {villain: station, hand: air}
    play: [check, fold]
```

A rule has:

- `name`: unique; the trace and the counts go by it.
- `kind`: `base` (the default), `modifier` or `override`.
- `when`: conditions that must all hold. A condition left out means "any".
- `play` (base, override): one row or a list of rows.
- `adjust` (modifier): factors for actions, and `size` for bet sizes:
  `{raise: x1.5, fold: x0.5, size: x1.2}`. `bet` and `raise` are one action.
- `weight`: how much the rule counts when it merges with others. The default
  is the number of conditions in `when`, so a narrower rule counts for more.
- `note`: free text, for where the rule came from.

### Rows

`<action> [size] [share]`: `fold`, `check`, `call`, `bet`/`raise` with a size,
`allin`. A row's share is the chance of playing it: `call 60%`. Rows without
a share split what the others leave: `[raise 3x 30%, call]` calls 70%.

Sizes:

| size | means |
|---|---|
| `2.5bb` | to 2.5 big blinds in this round |
| `3x` | to three times the bet faced (unopened before the flop: the big blind; after the flop with no bet faced it is nothing, so the smallest bet: use a pot share there) |
| `60% pot`, `1/3 pot`, `pot` | the bet or raise adds that share of the pot after calling |
| `min` | the smallest legal raise |
| `+1bb/limper`, `+1bb/caller`, `+1x/caller` | added to the size: `3bb +1bb/limper` |
| `+1bb`, `-1bb` | added or taken away once: `pot +1bb` |

A size too small or too large is moved into the legal range, and the trace
says so.

## How rules combine

1. Every rule whose conditions hold takes part.
2. If any overrides hold, they merge (a weighted average of their plays)
   and decide. Bases and modifiers do not apply.
3. Otherwise the bases merge: a weighted average of their rows. Then each
   modifier multiplies its actions, and the mix is scaled back to 100%.
4. When no base holds, the bot plays the odds: facing a bet it calls when
   its equity against a random hand is at least the price, and folds
   otherwise; with nothing to call it checks. Modifiers apply to this too.
   Bluffs and semi-bluffs come only from your rules.
5. A row that is not a legal move becomes the nearest one: fold with a free
   check checks, check facing a bet folds, call with nothing to call checks,
   a raise that is not possible calls.

## The trace

Every decision explains itself: one line for the spot, one per rule that
took part, one for the result.

```
#1 flop BTN (in position) AhTh on Td7h2h | bet cbet, bet 31% pot, villain CO | top_pair top kicker, nut_flush_draw, flush_draw, overcard, nut_flush_blocker, flush_blocker, top_pair_blocker (9 outs) | two_tone wet high | pot 8.5bb spr 11.5 price 0.19
  base     "value top pair+"        w2  40%  raise 2/3 pot 70%, call 30%
  base     "semibluff draws"        w3  60%  raise 3x 60%, call 40%
  modifier "raise small cbets more" raise x1.5
  => raise 2/3 pot 32%, call 27%, raise 3x 41% -> raise to 600
```

A base or override line gives its weight, its share of the merge and its
play. `Bot.Counts()` (and `CountsText`) say how often each rule took part
and how often the move played came from it.

## Conditions

| condition | values |
|---|---|
| `street` | preflop, flop, turn, river |
| `position` | UTG, HJ, CO, BTN, SB, BB (also LJ, MP, UTG1 at seven or more seats) |
| `in_position` | true or false, on every street: you act after the villain in the order after the flop (with no villain, after every seat still in). Before the flop too, so a button that opens is in position against the blinds |
| `players`, `multiway` | seats still in the hand; multiway is 3 or more |
| `action` | before the flop the betting you face: unopened, limped, open, 3bet, 4bet, 5bet. After it: unopened, bet, raise, reraise, and the lines cbet (the bet came from the previous street's last raiser), donk (from someone else), check_raise, checked_to |
| `limpers`, `callers` | numbers: calls of the big blind before any raise; calls of the bet you face |
| `opener`, `villain_position` | positions: the first raiser before the flop; the villain |
| `hero_was` | your last move before the flop: limper, opener, caller, 3bettor, 4bettor, none |
| `aggressor` | after the flop, the last raiser of the previous street: hero, villain, none |
| `prev` | the previous street: checked_through (no bet; before the flop, a limped pot), hero_checked, hero_called, hero_bet |
| `line` | each finished street after the flop: hero_checked_flop, hero_called_flop, hero_bet_flop (a bet or raise), checked_through_flop, and the same for the turn. `line: "hero_bet_flop and hero_bet_turn"` is two barrels |
| `pot_type` | how the pot was raised before the flop: limped, single_raised, 3bet, 4bet (or more) |
| `board` | paired, trips, rainbow, two_tone, monotone, connected, wet, dry, high (top card T+), low (9 or lower), ace_high; the latest card: new_overcard, new_flush_card, new_straight_card, new_pairs_board, new_blank |
| `hand` | see below |
| `bet` | the bet you face as a share of the pot before it: small (under 40%), medium (40-75%), large (75-110%), overbet; or a number |
| `flop_bet`, `turn_bet` | a finished street's first bet as a share of the pot that street began with, in the same bands or a number; no bet, no value |
| numbers | `pot`, `call`, `effective`, `size` (in big blinds), `spr`, `price`, `mdf`, `implied`, `equity`, `outs`, `players`, `limpers`, `callers`, `flop_bet`, `turn_bet` |
| `villain`, `behind`, `utg` ... `bb` | a label, `any` or `none`, for the villain, every player behind you, or the player in a position: see Opponents |
| `villain.<stat>`, `behind.<stat>`, `bb.<stat>` ... | `"> 40% min 30"`: see Opponents |

A check-raise you make is `action: bet` with `in_position: false` (you
checked, the bet came after you); `action: check_raise` is the other way
round, a check-raise made against you.

A value can be a list, meaning any of them: `position: [CO, BTN]`. Words
can be joined with `and` and negated with `not`: `hand: "top 20% and not pair"`,
`board: [dry and high, paired]`. A list is "or": `board: [low, connected]`
holds on a low board and on a connected one; a low, connected board (like
6-3-2) is `board: low and connected`.

Numbers compare with `<`, `<=`, `>`, `>=`, `=`, `!=`, against a number
(`0.3`, `30%`, `12bb`) or another number: `equity: "> price"`. A list is
any of them: `limpers: [1, 2]`. A number
with no value in a spot (the price with nothing to call) fails every
comparison.

- `price`: call / (pot + call), the equity a call needs.
- `mdf`: (pot - call) / pot, the share of hands a defender must continue with.
- `equity`: your share of pots against **one random hand**, the board to
  come dealt at random. It does not guess what the opponent holds from
  the betting; your rules carry that.
- `effective`: the chips behind that can still be matched, in big blinds.
- `spr`: effective / pot. `implied`: effective / call.
- `outs`: unseen cards that give you a straight or better.

### Hand words

Before the flop:

- `top 16%`: the best 16% of all starting holdings (counted in combos:
  a pair is 6, a suited hand 4, an offsuit hand 12), by this package's
  ranking, which is equity against one random hand. It is not any
  published chart. Pairs and big cards rank high and suited connectors
  lower than most charts put them, so `top 16%` and a pro's 16% chart
  share their size, not all their hands: to match a chart, write its
  hands as ranges or groups.
- `5-20%`: a band of that ranking.
- Ranges as pros print them: `AKs`, `77`, `AK` (suited and offsuit),
  `55+`, `A2s+`, `K9o+`, `22-66`, `A2s-A5s`, and lists `"QQ+, AKs, AKo"`.
- Groups: pair, small_pair (22-66), medium_pair (77-TT), big_pair (JJ+),
  premium (QQ+, AK), suited, offsuit, suited_ace, suited_king, ace_x,
  broadway, suited_broadway, offsuit_broadway, connector, suited_connector,
  suited_gapper (one gap: 97s), one_gapper and two_gapper (either suit:
  97, 96), king_x.

After the flop, what your hole cards make (a pair on the board is not
yours):

- Made hands: straight_flush, quads, full_house, flush, straight, set,
  trips, two_pair, overpair, top_pair (`top_pair_top_kicker`,
  `top_pair_good_kicker`, `top_pair_weak_kicker`: the best kicker left,
  the next two, or lower), middle_pair, weak_pair, high_card. Groups:
  one_pair, made (a pair or better), strong (two pair or better).
  underpair (a pocket pair below every board card), nut_flush (a flush
  with the best card of its suit not on the board), ace_high (no pair,
  holding an ace).
- Draws (flop and turn): flush_draw, nut_flush_draw, oesd, gutshot,
  straight_draw, combo_draw (flush and straight draw), draw (any of them),
  backdoor_flush, backdoor_straight, backdoor.
- overcards (both hole cards above the board), overcard (one), air (no
  pair and no draw).
- Blockers: flush_blocker and nut_flush_blocker (a card of the suit with
  the most board cards, when it has two or more; the best one missing from
  the board), top_pair_blocker.

## Opponents

The villain is the last player still in the hand who bet or raised;
with none, villain conditions do not hold. Stats count what each chair
did, of the chances it had:

| stat | counts |
|---|---|
| vpip, pfr | put chips in by choice / raised before the flop, of hands seen |
| limp | called the big blind as first in |
| 3bet, 4bet, fold_to_3bet | re-raised an open; re-raised a 3-bet; folded an open to a 3-bet |
| cbet, fold_to_cbet, check_raise | on the flop |
| barrel, fold_to_barrel | bet the turn after the flop's last bet or raise, when first to bet; folded to that turn bet |
| fold_to_4bet | folded a 3-bet to a 4-bet |
| fold_to_river_bet | folded to the river's first bet (seen only when the bot is asked to act after it) |
| aggression | bets and raises among bets, raises and calls after the flop |
| hands | hands the chair was seen in (no minimum needed) |

A stat condition needs its minimum: `villain.fold_to_3bet: "> 60% min 30"`
holds only after 30 chances. Labels name a set of them:
`labels: {nit: {vpip: "< 15% min 50", pfr: "< 10% min 50"}}`, then
`villain: nit`.

The same stats and labels read other players: `behind` is every player
still in the hand who acts after you on this street (all of them must
meet the condition), and a position in lower case (`bb`, `sb`, `btn`,
...) is the player in that seat, when it is not yours and that player is
still in the hand: `bb.3bet: "< 8% min 30"` before you open, or
`behind: nit`. A scope with no one in it never holds (`none` aside).

What a bot can count is limited by what it sees: it is shown a hand only
when it is asked to act, so a chair's move counts only when the bot saw
it (one move is inferred: when your bet ended the hand, every seat that
could have called it folded). A chair keeps its counts when a new player
sits in it.

# Poker engine: cards, hand strength and the six-seat hand

The rules of the league's game, no-limit hold'em for 2 to 9 seats, as one
package that every table plays through: the sessions, the six-seat table
and the bot SDK (`sdk/`) all play their hands with `RingHand`.

| piece | file | what it does |
|---|---|---|
| cards | `cards.go` | `Card` (rank*4 + suit), its two-character name (`String`, `ParseCard`), `Rank`, `Suit` |
| hand strength | `eval.go` | `Strength`: the showdown value of the best five of 5 to 7 cards; `HandCategory` and `CategoryName` say what it is in words |
| the hand | `ring.go` | `RingHand`: blinds, the order of play, open betting with the minimum raise, short all-ins, side pots, the odd chip and the runout, for 2 to 9 seats; `Legal` is what the seat to act may do, `Play` plays it. The file's header states the rules and where they come from |
| bot SDK | `sdk/` | write a bot (`Act(State) Action`), build it for the league, submit it and read its sessions (`sdk/README.md`) |

The engine package is Go's standard library only; `go.yaml.in/yaml/v3` in
`go.mod` is for `sdk/rules`.

## Build and test

From `poker/engine`:

```
go build ./...
go test ./...                 # add -short to skip the slower evaluator check
```

`eval_test.go` checks the evaluator against the published category counts
of every 5-card and every 7-card hand; `ring_test.go` checks each rule of
the hand, and that random hands conserve chips.

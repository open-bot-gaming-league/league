package arena

import (
	"fmt"
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The sandbox's tests seat their bots at a ring table. Each hand is
// played as session.Table plays one (engine.NewRingHand, sdk.RingState,
// sdk.PlayRing; this package cannot import session, which imports it),
// but the table is not a league table: where the league carries stacks
// from hand to hand, every hand here starts each seat at 100 big blinds,
// so a table's chips are the sum of independent hands. The button moves
// one seat on each hand. The seed picks
// each hand's cards and seeds each seat's State.Rand: the same seats and
// seed play the same table.

const (
	tableSmallBlind = 50
	tableBigBlind   = 100
	tableBuyIn      = 100 * tableBigBlind
)

// tableResult is how a table went: each chair's chips won (negative: lost).
type tableResult struct {
	Hands int
	Net   []int
}

// playTable plays hands hands at a table of len(seats) chairs, seats[i] in
// chair i. A move the engine refuses ends the table with an error naming
// the hand; an arena Bot never makes one (Act plays CheckOrFold for it).
func playTable(seats []sdk.Bot, hands int, seed uint64) (tableResult, error) {
	n := len(seats)
	deck := rand.New(rand.NewPCG(seed, 0))
	rands := make([]*rand.Rand, n)
	for i := range rands {
		rands[i] = rand.New(rand.NewPCG(seed, uint64(i)+1))
	}
	res := tableResult{Net: make([]int, n)}
	for k := 1; k <= hands; k++ {
		stacks := make([]int, n)
		for i := range stacks {
			stacks[i] = tableBuyIn
		}
		p := deck.Perm(52)
		cards := make([]engine.Card, engine.RingCards(n))
		for i := range cards {
			cards[i] = engine.Card(p[i])
		}
		h, err := engine.NewRingHand(stacks, (k-1)%n, tableSmallBlind, tableBigBlind, cards)
		if err != nil {
			return res, err
		}
		for !h.Over() {
			seat := h.ToAct()
			a := seats[seat].Act(sdk.RingState(h, k, seat, tableBigBlind, rands[seat]))
			if err := sdk.PlayRing(h, a); err != nil {
				return res, fmt.Errorf("hand %d, chair %d (%T): %w", k, seat, seats[seat], err)
			}
		}
		for i, s := range h.Seats {
			res.Net[i] += s.Stack - tableBuyIn
		}
		res.Hands = k
	}
	return res, nil
}

// raiser is the raiser guest (testdata/guests/raiser) as a native bot: it
// raises the pot with a pair or better, and otherwise checks or calls.
type raiser struct{}

func (raiser) Act(s sdk.State) sdk.Action {
	if s.Made() >= sdk.Pair {
		return s.RaisePot(1)
	}
	return s.CheckOrCall()
}

// opponents are the five native bots that sit with the bot under test in
// chairs 1 to 5: raisers that bet, so folding and calling end a table
// with different chips, and callers that take hands to showdown.
func opponents() []sdk.Bot {
	return []sdk.Bot{raiser{}, checkCaller{}, raiser{}, checkCaller{}, raiser{}}
}

// ringTable plays b in chair 0 with opponents() for hands hands.
func ringTable(b sdk.Bot, hands int, seed uint64) (tableResult, error) {
	return playTable(append([]sdk.Bot{b}, opponents()...), hands, seed)
}

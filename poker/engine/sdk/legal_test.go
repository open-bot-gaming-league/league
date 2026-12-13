package sdk

import (
	"math/rand/v2"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// TestLegalAllowsWhatTheEngineAccepts: at every decision of random
// six-seat hands, Allows agrees with the engine on a spread of moves,
// legal and not.
func TestLegalAllowsWhatTheEngineAccepts(t *testing.T) {
	r := rand.New(rand.NewPCG(3, 4))
	checked := 0
	for hand := range 300 {
		p := r.Perm(52)
		cs := make([]engine.Card, engine.RingCards(6))
		for i := range cs {
			cs[i] = engine.Card(p[i])
		}
		h, err := engine.NewRingHand([]int{10000, 10000, 4000, 10000, 700, 10000}, hand%6, 50, 100, cs)
		if err != nil {
			t.Fatal(err)
		}
		for !h.Over() {
			s := RingState(h, hand+1, h.ToAct(), 100, r)
			l := s.Legal
			for _, a := range []Action{
				{Kind: Fold}, {Kind: Check}, {Kind: Call}, {Kind: Kind(4)}, {Kind: Kind(-1)},
				{Kind: Raise, To: l.MinTo - 1}, {Kind: Raise, To: l.MinTo}, {Kind: Raise, To: l.MaxTo},
				{Kind: Raise, To: l.MaxTo + 1}, {Kind: Raise, To: 0},
			} {
				if engineOK := PlayRing(h.Clone(), a) == nil; engineOK != l.Allows(a) {
					t.Fatalf("hand %d, %v with %+v: Allows says %v, the engine %v", hand, a, l, l.Allows(a), engineOK)
				}
				checked++
			}
			if err := PlayRing(h, Random{}.Act(s)); err != nil {
				t.Fatal(err)
			}
		}
	}
	t.Logf("%d moves checked", checked)
}

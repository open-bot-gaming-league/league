package session

import (
	"bytes"
	"reflect"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// ring deals a hand from card names and plays moves on it: seat, kind, to.
func ring(t *testing.T, stacks []int, cards string, moves ...[3]int) *engine.RingHand {
	t.Helper()
	var cs []engine.Card
	for _, f := range bytes.Fields([]byte(cards)) {
		c, err := engine.ParseCard(string(f))
		if err != nil {
			t.Fatal(err)
		}
		cs = append(cs, c)
	}
	h, err := engine.NewRingHand(stacks, 0, 50, 100, cs)
	if err != nil {
		t.Fatal(err)
	}
	for _, m := range moves {
		if h.ToAct() != m[0] {
			t.Fatalf("seat %d to act, not %d", h.ToAct(), m[0])
		}
		if err := h.Play(engine.ActionKind(m[1]), m[2]); err != nil {
			t.Fatal(err)
		}
	}
	return h
}

const deal = "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac"

// A short all-in makes a side pot the folded seat's chips are in; a bet no
// one called is returned, not a pot.
func TestPots(t *testing.T) {
	f, c, b := int(engine.ActFold), int(engine.ActCall), int(engine.ActBet)
	// Button 0; 1 posts 50, 2 posts 100, 3 acts first.
	h := ring(t, []int{1000, 1000, 1000, 300}, deal,
		[3]int{3, b, 300}, // all-in
		[3]int{0, b, 800},
		[3]int{1, f, 0},
		[3]int{2, f, 0})
	ps, ret := Pots(h)
	want := []Pot{{Amount: 50 + 100 + 300 + 300, Eligible: []int{0, 3}}}
	if !reflect.DeepEqual(ps, want) || ret == nil || *ret != (Blind{Seat: 0, Amount: 500}) {
		t.Fatalf("pots %+v, returned %+v", ps, ret)
	}
	// Two all-ins below a call: a main pot and a side pot.
	h = ring(t, []int{1000, 1000, 1000, 300}, deal,
		[3]int{3, b, 300},
		[3]int{0, b, 1000},
		[3]int{1, c, 1000},
		[3]int{2, f, 0})
	ps, ret = Pots(h)
	want = []Pot{{Amount: 300*3 + 100, Eligible: []int{0, 1, 3}}, {Amount: 700 * 2, Eligible: []int{0, 1}}}
	if !reflect.DeepEqual(ps, want) || ret != nil {
		t.Fatalf("pots %+v, returned %+v", ps, ret)
	}
}

// A bet no one called stays in the hand's put and inRound, as chips put in,
// and comes back to its seat in won and as Pots' returned: the state's
// accounting (API.md), which a view of the pot must take the returned
// bet out of. Dealt out to the river after its all-ins, a hand's last
// inRound is a new round's, 0, whatever was returned.
func TestAnUncalledBetIsPutAndReturned(t *testing.T) {
	f, c, ch, b := int(engine.ActFold), int(engine.ActCall), int(engine.ActCheck), int(engine.ActBet)
	six := "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac 2d 3h 4s 5c"
	// Button 0; 1 posts 50, 2 posts 100. 3 raises to 400, 2 calls; on the
	// flop 2 checks, 3 bets 550 and 2 folds.
	h := ring(t, []int{20000, 20000, 20000, 20000, 20000, 20000}, six,
		[3]int{3, b, 400}, [3]int{4, f, 0}, [3]int{5, f, 0}, [3]int{0, f, 0}, [3]int{1, f, 0}, [3]int{2, c, 400},
		[3]int{2, ch, 0}, [3]int{3, b, 550}, [3]int{2, f, 0})
	if !h.Over() {
		t.Fatal("the hand is not over")
	}
	ps, ret := Pots(h)
	put := 0
	for _, s := range h.Seats {
		put += s.Put
	}
	if len(ps) != 1 || ps[0].Amount != 850 || ret == nil || *ret != (Blind{Seat: 3, Amount: 550}) || put != 1400 {
		t.Fatalf("pots %+v, returned %+v, put %d", ps, ret, put)
	}
	if s := h.Seats[3]; s.Put != 950 || s.InRound != 550 || h.Won()[3] != 1400 || s.Stack != 20450 {
		t.Fatalf("the bettor: put %d, inRound %d, won %d, stack %d", s.Put, s.InRound, h.Won()[3], s.Stack)
	}
	// All-in on the flop for more than the caller has, then the board.
	h = ring(t, []int{20000, 20000, 5000, 20000}, deal,
		[3]int{3, f, 0}, [3]int{0, f, 0}, [3]int{1, c, 100}, [3]int{2, ch, 0},
		[3]int{1, b, 19900}, [3]int{2, c, 4900})
	if _, ret := Pots(h); !h.Over() || ret == nil || *ret != (Blind{Seat: 1, Amount: 15000}) || h.Seats[1].InRound != 0 {
		t.Fatalf("over %v, returned %+v, inRound %d", h.Over(), ret, h.Seats[1].InRound)
	}
}

// The first wager of a round after the flop is a bet; before the flop the
// big blind has opened, so every wager is a raise.
func TestEventKinds(t *testing.T) {
	ch, c, b := int(engine.ActCheck), int(engine.ActCall), int(engine.ActBet)
	h := ring(t, []int{1000, 1000, 1000, 1000}, deal,
		[3]int{3, b, 300}, [3]int{0, c, 300}, [3]int{1, c, 300}, [3]int{2, c, 300},
		[3]int{1, ch, 0}, [3]int{2, b, 200}, [3]int{3, b, 600})
	var got []string
	for _, e := range Events(h) {
		got = append(got, e.Kind)
	}
	if want := []string{"raise", "call", "call", "call", "check", "bet", "raise"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("%v, want %v", got, want)
	}
}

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

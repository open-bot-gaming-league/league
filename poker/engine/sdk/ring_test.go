package sdk

import (
	"math/rand/v2"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

func ringHand(t *testing.T, stacks []int, button int) *engine.RingHand {
	t.Helper()
	p := rand.New(rand.NewPCG(1, 2)).Perm(52)
	cs := make([]engine.Card, engine.RingCards(len(stacks)))
	for i := range cs {
		cs[i] = engine.Card(p[i])
	}
	h, err := engine.NewRingHand(stacks, button, 50, 100, cs)
	if err != nil {
		t.Fatal(err)
	}
	return h
}

// A ring State shows every chair and the button; the heads-up fields stay 0.
func TestRingState(t *testing.T) {
	h := ringHand(t, []int{20000, 20000, 20000, 150}, 3)
	// Button 3, small blind 0, big blind 1; seat 2 is first to act.
	if err := PlayRing(h, Action{Kind: Raise, To: 300}); err != nil {
		t.Fatal(err)
	}
	if err := PlayRing(h, Action{Kind: Call}); err != nil { // seat 3, all-in for 150
		t.Fatal(err)
	}
	if err := PlayRing(h, Action{Kind: Fold}); err != nil { // seat 0
		t.Fatal(err)
	}
	s := RingState(h, 7, 1, 100, nil)
	if s.Hand != 7 || s.Seat != 1 || s.Button != 3 || s.Round != Preflop || s.Hole != h.Seats[1].Hole {
		t.Fatalf("hand %d seat %d button %d round %v", s.Hand, s.Seat, s.Button, s.Round)
	}
	want := []SeatState{{19950, 50, true}, {19900, 100, false}, {19700, 300, false}, {0, 150, false}}
	for i, w := range want {
		if s.Seats[i] != w {
			t.Fatalf("seat %d: %+v, want %+v", i, s.Seats[i], w)
		}
	}
	if s.Pot != 600 || s.Stack != 19900 || s.InRound != 100 || s.OppStack != 0 || s.OppInRound != 0 {
		t.Fatalf("pot %d stack %d in round %d opp %d/%d", s.Pot, s.Stack, s.InRound, s.OppStack, s.OppInRound)
	}
	if s.Legal != (Legal{Fold: true, Call: 200, MinTo: 500, MaxTo: 20000}) {
		t.Fatalf("legal %+v", s.Legal)
	}
	if len(s.History) != 3 || s.History[0] != (Event{Seat: 2, Round: Preflop, Kind: Raise, To: 300, Cost: 300}) {
		t.Fatalf("history %+v", s.History)
	}
}

// Two seats at a ring fill the heads-up fields too.
func TestRingStateHeadsUp(t *testing.T) {
	h := ringHand(t, []int{20000, 5000}, 0)
	s := RingState(h, 1, 0, 100, nil)
	if s.OppStack != 4900 || s.OppInRound != 100 || s.Stack != 19950 || s.InRound != 50 {
		t.Fatalf("%+v", s)
	}
}

// Facing at a ring: a raise answered by a call is still faced by the seats
// after them, and the blinds alone are not.
func TestRingFacing(t *testing.T) {
	h := ringHand(t, []int{20000, 20000, 20000, 20000}, 2)
	// Button 2: seat 3 small blind, seat 0 big blind, seat 1 first to act.
	if s := RingState(h, 1, 1, 100, nil); s.Facing() {
		t.Fatal("the big blind alone is faced")
	}
	for _, a := range []Action{{Kind: Call}, {Kind: Raise, To: 300}, {Kind: Call}} { // seats 1, 2, 3
		if err := PlayRing(h, a); err != nil {
			t.Fatal(err)
		}
	}
	if s := RingState(h, 1, 0, 100, nil); !s.Facing() || s.Legal.Call != 200 {
		t.Fatalf("seat 0 owes %d to seat 2's raise, answered by seat 3's call: Facing %v", s.Legal.Call, s.Facing())
	}
}

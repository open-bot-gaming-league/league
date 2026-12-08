package sdk

import (
	"math"
	"strconv"
	"strings"
	"testing"
)

// after plays moves at a six-seat table (button 0: small blind 1, big
// blind 2, then 3, 4 and 5; blinds 50/100) and returns what the seat then
// to act sees. Moves: f fold, k check, c call, rN raise to N.
func after(t *testing.T, stacks []int, moves string) State {
	t.Helper()
	h := ringHand(t, stacks, 0)
	for _, m := range strings.Fields(moves) {
		a := Action{Kind: map[byte]Kind{'f': Fold, 'k': Check, 'c': Call, 'r': Raise}[m[0]]}
		if a.Kind == Raise {
			a.To, _ = strconv.Atoi(m[1:])
		}
		if err := PlayRing(h, a); err != nil {
			t.Fatalf("%s: %v", m, err)
		}
	}
	return RingState(h, 1, h.ToAct(), 100, nil)
}

func six(short map[int]int) []int {
	s := []int{20000, 20000, 20000, 20000, 20000, 20000}
	for c, n := range short {
		s[c] = n
	}
	return s
}

func TestBetting(t *testing.T) {
	for _, c := range []struct {
		name    string
		stacks  []int
		moves   string
		seat    int // the seat to act
		raises  int
		last    int // LastRaiser of this round
		limpers int
		inPos   bool
		bb      bool
	}{
		{"unopened", six(nil), "", 3, 0, -1, 0, false, false},
		{"one limper", six(nil), "c f", 5, 0, -1, 1, false, false},
		{"an open, to the cutoff", six(nil), "r250 f", 5, 1, 3, 0, true, false},
		{"an open, to the big blind", six(nil), "r250 f f f f", 2, 1, 3, 0, false, true},
		{"a full 3-bet", six(nil), "r250 r400", 5, 2, 4, 0, true, false},
		{"a call after an open is no limp", six(nil), "r250 c", 5, 1, 3, 0, true, false},
		// A short all-in to 130, called: no full raise, and the call is no limp.
		{"a call of a short all-in is no limp", six(map[int]int{3: 130}), "r130 c", 5, 0, -1, 0, false, false},
		{"limp then raise", six(nil), "c r400 f f f", 2, 1, 4, 1, false, true},
		// The opener faces a 300 all-in over its 250: 50 more, less than a
		// full raise (150), so still one raise, and the last raiser is itself.
		{"a short all-in over an open", six(map[int]int{4: 300}), "r250 r300 f f f f", 3, 1, 3, 0, false, false},
		// Two short all-ins over an open: neither raises by 150 over the bet
		// before it (300 is +50, 410 is +110), so still one raise.
		{"two short all-ins", six(map[int]int{4: 300, 5: 410}), "r250 r300 r410 f f f", 3, 1, 3, 0, false, false},
		{"a full raise after a short all-in", six(map[int]int{4: 300}), "r250 r300 r450 f f f", 3, 2, 5, 0, false, false},
	} {
		s := after(t, c.stacks, c.moves)
		if s.Seat != c.seat {
			t.Fatalf("%s: seat %d to act, want %d", c.name, s.Seat, c.seat)
		}
		if got := [5]any{s.FullRaises(), s.LastRaiser(s.Round), s.Limpers(), s.InPosition(), s.IsBigBlind()}; got != [5]any{c.raises, c.last, c.limpers, c.inPos, c.bb} {
			t.Errorf("%s: raises, last raiser, limpers, in position, big blind = %v, want %v", c.name, got, [5]any{c.raises, c.last, c.limpers, c.inPos, c.bb})
		}
	}
}

// Short all-ins can add up to reopen the betting though none is a full
// raise: over an open to 250, 300 then 410 leave the opener 160 behind.
// (The button calls, so someone is left to raise against.)
func TestShortAllInsReopen(t *testing.T) {
	s := after(t, six(map[int]int{4: 300, 5: 410}), "r250 r300 r410 c f f")
	if s.FullRaises() != 1 || !s.Legal.CanRaise() || s.Legal.Call != 160 {
		t.Fatalf("raises %d, may raise %v, call %d", s.FullRaises(), s.Legal.CanRaise(), s.Legal.Call)
	}
}

// After the flop: a bet is the first raise; the preflop raiser is
// remembered; an all-in bet below the big blind is not a full raise.
func TestBettingAfterTheFlop(t *testing.T) {
	s := after(t, six(nil), "r250 f f c f f k") // 3 opens, 0 (button) calls; flop: 3 checks, 0 to act
	if s.Round != Flop || s.Seat != 0 || s.FullRaises() != 0 || s.LastRaiser(Preflop) != 3 || s.LastRaiser(Flop) != -1 {
		t.Fatalf("flop: round %v seat %d raises %d preflop raiser %d", s.Round, s.Seat, s.FullRaises(), s.LastRaiser(Preflop))
	}
	s = after(t, six(nil), "r250 f f c f f r325") // 3 bets the flop into 0
	if s.FullRaises() != 1 || s.LastRaiser(Flop) != 3 || !s.InPosition() {
		t.Fatalf("a flop bet: raises %d, raiser %d, in position %v", s.FullRaises(), s.LastRaiser(Flop), s.InPosition())
	}
	s = after(t, six(map[int]int{1: 130}), "c c c c c k r30") // all limp; flop: the small blind is all-in for 30
	if s.FullRaises() != 0 || s.LastRaiser(Flop) != -1 {
		t.Fatalf("a 30 all-in bet: raises %d, raiser %d", s.FullRaises(), s.LastRaiser(Flop))
	}
}

// Heads-up the button is the small blind: the other seat is the big blind,
// and the button acts last after the flop.
func TestBettingHeadsUp(t *testing.T) {
	h := ringHand(t, []int{20000, 20000}, 0)
	if err := PlayRing(h, Action{Kind: Raise, To: 250}); err != nil { // the button opens
		t.Fatal(err)
	}
	s := RingState(h, 1, 1, 100, nil)
	if !s.IsBigBlind() || s.InPosition() || s.FullRaises() != 1 {
		t.Fatalf("heads-up big blind: big blind %v, in position %v, raises %d", s.IsBigBlind(), s.InPosition(), s.FullRaises())
	}
}

func TestPrice(t *testing.T) {
	s := after(t, six(map[int]int{4: 300}), "r250 r300 f f f f") // 50 to call into 700
	if got := s.Price(); math.Abs(got-50.0/750) > 1e-12 {
		t.Errorf("price %v, want 50/750", got)
	}
	if s = after(t, six(nil), "c c c c c"); s.Price() != 0 { // the big blind's free option
		t.Errorf("price with nothing to call: %v", s.Price())
	}
}

package sdk

import (
	"math/rand/v2"
	"testing"
)

func TestFacing(t *testing.T) {
	s := State{Seat: BigBlind, Round: Flop, History: []Event{
		{Seat: SmallBlind, Round: Preflop, Kind: Call},
		{Seat: BigBlind, Round: Preflop, Kind: Check},
		{Seat: BigBlind, Round: Flop, Kind: Check},
		{Seat: SmallBlind, Round: Flop, Kind: Raise},
	}}
	if !s.Facing() {
		t.Error("a bet after our check: not facing it")
	}
	s.History = s.History[:3]
	if s.Facing() {
		t.Error("our own check: facing")
	}
	s.History = append(s.History[:2], Event{Seat: SmallBlind, Round: Preflop, Kind: Raise})
	if s.Facing() {
		t.Error("last round's raise counted in this round")
	}
}

func TestMade(t *testing.T) {
	cards := func(names ...string) []Card {
		out := make([]Card, len(names))
		for i, n := range names {
			c, err := ParseCard(n)
			if err != nil {
				t.Fatal(err)
			}
			out[i] = c
		}
		return out
	}
	for _, tc := range []struct {
		hole, board []Card
		want        Category
	}{
		{cards("As", "Ad"), nil, Pair},
		{cards("As", "Kd"), nil, HighCard},
		{cards("As", "Kd"), cards("Ac", "Kh", "2s"), TwoPair},
		{cards("9h", "Th"), cards("Jh", "Qh", "Kh", "2d"), StraightFlush},
	} {
		s := State{Hole: [2]Card(tc.hole), Board: tc.board}
		if got := s.Made(); got != tc.want {
			t.Errorf("%v on %v: %v, want %v", tc.hole, tc.board, got, tc.want)
		}
	}
	if StraightFlush.String() != "a straight flush" || HighCard.String() != "high card" {
		t.Error("category names out of step with the engine's")
	}
}

// Equity: against one random hand, aces win about 85% before the flop,
// seven-deuce about 35%, the nuts on the river always; a seed repeats it.
func TestEquity(t *testing.T) {
	at := func(hole, board string, seed uint64) float64 {
		s := State{Rand: rand.New(rand.NewPCG(seed, 0))}
		for i := 0; i+1 < len(hole); i += 2 {
			s.Hole[i/2], _ = ParseCard(hole[i : i+2])
		}
		for i := 0; i+1 < len(board); i += 2 {
			c, _ := ParseCard(board[i : i+2])
			s.Board = append(s.Board, c)
		}
		return s.Equity(4000)
	}
	for _, tc := range []struct {
		hole, board string
		lo, hi      float64
	}{
		{"AcAd", "", 0.82, 0.88},
		{"7c2d", "", 0.31, 0.38},
		{"AhKh", "QhJhTh2c3d", 1, 1},
		{"7c2d", "AsAhAdKsKh", 0.4, 0.5}, // the board plays: a split (half) unless they hold the last ace or king
	} {
		if e := at(tc.hole, tc.board, 1); e < tc.lo || e > tc.hi {
			t.Errorf("%s on %q: equity %.3f, want %.2f-%.2f", tc.hole, tc.board, e, tc.lo, tc.hi)
		}
	}
	if at("9c8c", "Ks7c2d", 5) != at("9c8c", "Ks7c2d", 5) {
		t.Error("the same seed gave two answers")
	}
}

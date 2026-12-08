package main

import (
	"math/rand/v2"
	"strconv"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// spot plays moves at a six-seat table (button 0: small blind 1, big
// blind 2, then 3, 4 and 5; 100 big blinds each, blinds 50/100) and
// returns what the seat then to act sees (in shortShove chair 4 has 300
// chips), holding hole and, after the
// flop, board. Moves: f fold, k check, c call, rN raise to N.
func spot(t *testing.T, moves, hole, board string) sdk.State {
	t.Helper()
	stacks := []int{10000, 10000, 10000, 10000, 10000, 10000}
	if moves == shortShove {
		stacks[4] = 300
	}
	if moves == flopShortBet {
		stacks[3] = 330
	}
	deck := make([]engine.Card, 52)
	for i := range deck {
		deck[i] = engine.Card(i)
	}
	h, err := engine.NewRingHand(stacks, 0, 50, 100, deck[:engine.RingCards(6)])
	if err != nil {
		t.Fatal(err)
	}
	for _, m := range strings.Fields(moves) {
		a := sdk.Action{Kind: map[byte]sdk.Kind{'f': sdk.Fold, 'k': sdk.Check, 'c': sdk.Call, 'r': sdk.Raise}[m[0]]}
		if a.Kind == sdk.Raise {
			a.To, _ = strconv.Atoi(m[1:])
		}
		if err := sdk.PlayRing(h, a); err != nil {
			t.Fatalf("%s: %v", m, err)
		}
	}
	s := sdk.RingState(h, 1, h.ToAct(), 100, rand.New(rand.NewPCG(1, 2)))
	cards := func(list string) []sdk.Card {
		var cs []sdk.Card
		for _, n := range strings.Fields(list) {
			c, err := sdk.ParseCard(n)
			if err != nil {
				t.Fatal(err)
			}
			cs = append(cs, c)
		}
		return cs
	}
	copy(s.Hole[:], cards(hole))
	if len(s.Board) > 0 {
		s.Board = cards(board)
	}
	return s
}

// The moves that bring each rule's spot about.
const (
	foldedToCO   = "f f f"                  // chair 5 (CO), nobody in yet
	limpedToBTN  = "c f f"                  // the button, after one limper
	openToBTN    = "r250 f f"               // the button, behind a raise: in position
	openToSB     = "r250 f f f"             // the small blind, facing a raise: out of position
	openToBB     = "r250 f f f f"           // the big blind, facing a raise
	threeBetBack = "r250 f f r750 f f"      // the opener (chair 3), facing a 3-bet
	flopOpener   = "r250 f f c f f"         // the flop, to the preflop raiser (chair 3)
	flopCaller   = "r250 f f c f f k"       // the flop, to the caller (the button), checked to
	flopBetInto  = "r250 f f c f f r325"    // the flop, to the button, facing a 325 bet into 650
	limpedToBB   = "c f f f f"              // the big blind's option after one limp
	shortShove   = "r250 r300 f f f f"      // chair 3 (UTG) opened; chair 4 (HJ), 300 chips, went all-in for less than a full raise
	flopShortBet = "c r250 f f f c c k r80" // the flop, to chair 4 (the preflop raiser); chair 3, 330 chips, is all-in for 80
)

func TestRules(t *testing.T) {
	raise := func(to int) sdk.Action { return sdk.Action{Kind: sdk.Raise, To: to} }
	call, check, fold := sdk.Action{Kind: sdk.Call}, sdk.Action{Kind: sdk.Check}, sdk.Action{Kind: sdk.Fold}
	for _, c := range []struct {
		rule               string
		moves, hole, board string
		want               sdk.Action
	}{
		{"1 open the top 18%", foldedToCO, "Ah 9c", "", raise(250)},
		{"2 raise one limper", limpedToBTN, "Ah 9c", "", raise(400)},
		{"3 3-bet in position", openToBTN, "Ah Kh", "", raise(750)},
		{"4 3-bet out of position", openToSB, "Ah Kh", "", raise(875)},
		{"5 call an open", openToBTN, "Ah Qc", "", call},
		{"6 big blind defends", openToBB, "Ah 7c", "", call},
		{"6 not outside the big blind", openToBTN, "Ah 7c", "", fold},
		{"7 all-in over a 3-bet", threeBetBack, "Qh Qc", "", raise(10000)},
		{"8 call a 3-bet", threeBetBack, "Ah Kc", "", call},
		{"9 fold the rest", foldedToCO, "7h 2c", "", fold},
		{"a short all-in is not a 3-bet", shortShove, "Kh Qh", "", call},
		{"9 check when free", limpedToBB, "7h 2c", "", check},
		{"10 bet a strong hand", flopOpener, "Ah Ac", "Ad 7c 2h", raise(433)},
		{"10 raise a strong hand", flopBetInto, "Ah Ac", "Ad 7c 2h", raise(1192)},
		{"11 continuation bet", flopOpener, "3h 2c", "Ad Kc Qh", raise(325)},
		{"11 only the preflop raiser", flopCaller, "3h 2c", "Ad Kc Qh", check},
		{"11 not over a short all-in bet: the odds", flopShortBet, "3h 2c", "Ad Kc Qh", call},
		{"odds: call at a good price", flopBetInto, "Th 9c", "Kd 7c 2h", call},
		{"odds: fold at a bad price", flopBetInto, "3h 2c", "Ad Kc Qh", fold},
	} {
		s := spot(t, c.moves, c.hole, c.board)
		if got := Decide(s); got != c.want {
			x := classify(spot(t, c.moves, c.hole, c.board))
			t.Errorf("rule %s: %v, want %v (%+v)", c.rule, got, c.want, x)
		}
	}
}

// Every band's hands are real, distinct hand names, and the bands are in
// order: a typo would silently drop a hand to "no band".
func TestBands(t *testing.T) {
	seen := map[string]bool{}
	last := 0.0
	for _, b := range bands {
		if b.top <= last {
			t.Errorf("band %v after %v", b.top, last)
		}
		last = b.top
		for _, h := range strings.Fields(b.hands) {
			hole := "Ah Kd"
			switch {
			case len(h) == 2 && h[0] == h[1]:
				hole = string(h[0]) + "h " + string(h[1]) + "d"
			case len(h) == 3 && h[2] == 's':
				hole = string(h[0]) + "h " + string(h[1]) + "h"
			case len(h) == 3 && h[2] == 'o' && h[0] != h[1]:
				hole = string(h[0]) + "h " + string(h[1]) + "d"
			default:
				t.Fatalf("%q is not a hand", h)
			}
			if seen[h] {
				t.Errorf("%s twice", h)
			}
			seen[h] = true
			var cs [2]sdk.Card
			for i, n := range strings.Fields(hole) {
				c, err := sdk.ParseCard(n)
				if err != nil {
					t.Fatalf("%s: %v", h, err)
				}
				cs[i] = c
			}
			if got := topOf(cs); got != b.top {
				t.Errorf("%s: band %v, want %v", h, got, b.top)
			}
		}
	}
}

// Rule 1's 2.5 big blinds rounds to the nearest chip: with a big blind
// of 101, an open is to 253, not 252.
func TestOpenSizeRounds(t *testing.T) {
	s := spot(t, foldedToCO, "Ah 9c", "")
	s.BigBlind = 101
	if got := Decide(s); got != (sdk.Action{Kind: sdk.Raise, To: 253}) {
		t.Errorf("open with a 101-chip big blind: %v, want raise to 253", got)
	}
}

package stickleback

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"math"
	"testing"
)

func TestBoardTextures(t *testing.T) {
	for _, c := range []struct {
		cards       []sdk.Card
		pair, flush bool
	}{
		{[]sdk.Card{0, 4, 9}, false, false}, {[]sdk.Card{0, 1, 8}, true, false},
		{[]sdk.Card{0, 4, 8}, false, true}, {[]sdk.Card{0, 1, 4, 8}, true, true},
	} {
		p, f := textures(c.cards)
		if p != c.pair || f != c.flush {
			t.Fatalf("%v: pair %v flush %v", c.cards, p, f)
		}
	}
}

func TestAggressionUsesOnlyLastPriorPrefix(t *testing.T) {
	b := New(Genome{})
	b.observe(sdk.State{Hand: 1, History: []sdk.Event{{Seat: 1, Round: sdk.Preflop, Kind: sdk.Raise}}})
	tail := []sdk.Event{{Seat: 1, Round: sdk.Preflop, Kind: sdk.Raise}, {Seat: 1, Round: sdk.Flop, Kind: sdk.Raise}, {Seat: 2, Round: sdk.Flop, Kind: sdk.Call}}
	b.observe(sdk.State{Hand: 1, History: tail})
	if a := b.aggression(1); a != 0 {
		t.Fatalf("same hand contributed: %v", a)
	}
	b.observe(sdk.State{Hand: 2})
	if b.postDecisions[1] != 1 || b.postRaises[1] != 1 || math.Abs(b.aggression(1)-(5.0/21-.2)) > 1e-12 || b.aggression(2) >= 0 || b.aggression(-1) != 0 {
		t.Fatal("wrong prefix count")
	}
}

func TestCallPositionOrder(t *testing.T) {
	g := Genome{CallOffsetBTN: 1, CallOffsetSB: 2, CallOffsetBB: 3, CallOffsetUTG: 4, CallOffsetCO: 6}
	for i, w := range []float64{1, 2, 3, 4, 0, 6} {
		if g.callOffset(i) != w {
			t.Fatalf("seat offset %d", i)
		}
	}
}

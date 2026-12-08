package search

import (
	"math/rand/v2"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func cards(t *testing.T, names ...string) []sdk.Card {
	t.Helper()
	cs := make([]sdk.Card, len(names))
	for i, n := range names {
		c, err := sdk.ParseCard(n)
		if err != nil {
			t.Fatal(err)
		}
		cs[i] = c
	}
	return cs
}

func hole(cs []sdk.Card) [2]sdk.Card { return [2]sdk.Card{cs[0], cs[1]} }

// Percentiles order hands as a player would: aces at the top before the
// flop and seven-deuce near the bottom; on a board, a set over top pair
// over a draw over nothing.
func TestPercentilesOrderHands(t *testing.T) {
	h := newHands(rand.New(rand.NewPCG(1, 2)))
	aa, kq, t72 := h.pct(hole(cards(t, "As", "Ah")), nil), h.pct(hole(cards(t, "Ks", "Qs")), nil), h.pct(hole(cards(t, "7c", "2d")), nil)
	if !(aa > 0.99 && kq > 0.85 && kq < aa && t72 < 0.1) {
		t.Errorf("preflop: AA %.3f KQs %.3f 72o %.3f", aa, kq, t72)
	}
	board := cards(t, "Kd", "8s", "3h")
	set := h.pct(hole(cards(t, "8c", "8d")), board)
	top := h.pct(hole(cards(t, "Kc", "Jd")), board)
	draw := h.pct(hole(cards(t, "As", "5s")), cards(t, "Ks", "8s", "3h"))
	air := h.pct(hole(cards(t, "6c", "4d")), board)
	if !(set > top && top > draw && draw > air && set > 0.95 && air < 0.3) {
		t.Errorf("flop: set %.3f top pair %.3f flush draw %.3f nothing %.3f", set, top, draw, air)
	}
}

// Over hands drawn at random, a card-aware opponent folds, calls and
// raises about as often as its card-blind frequencies say.
func TestTiltKeepsTheRates(t *testing.T) {
	for _, p := range [][oppMoves]float64{{0.4, 0.45, 0.15}, {0.7, 0.25, 0.05}, {0, 0.7, 0.3}} {
		var got [oppMoves]float64
		const n = 10_000
		for i := range n {
			q := tilt(p, (float64(i)+0.5)/n)
			for k := range q {
				got[k] += q[k] / n
			}
		}
		for k := range got {
			if d := got[k] - p[k]; d > 0.04 || d < -0.04 {
				t.Errorf("%v: rates %v", p, got)
				break
			}
		}
	}
}

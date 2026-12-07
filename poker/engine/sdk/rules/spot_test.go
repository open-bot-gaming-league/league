package rules

import (
	"math/rand/v2"
	"slices"
	"strconv"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// spotAfter plays moves at a six-seat table (button 0: SB 1, BB 2, UTG 3,
// HJ 4, CO 5; 100bb each, blinds 50/100) and reads the spot of the seat
// then to act. Moves: f fold, k check, c call, rN raise to N.
func spotAfter(t *testing.T, moves string) *Spot {
	t.Helper()
	deck := make([]engine.Card, 52)
	for i := range deck {
		deck[i] = engine.Card(51 - i)
	}
	h, err := engine.NewRingHand([]int{10000, 10000, 10000, 10000, 10000, 10000}, 0, 50, 100, deck[:engine.RingCards(6)])
	if err != nil {
		t.Fatal(err)
	}
	for _, m := range strings.Fields(moves) {
		a := sdk.Action{}
		switch m[0] {
		case 'f':
			a.Kind = sdk.Fold
		case 'k':
			a.Kind = sdk.Check
		case 'c':
			a.Kind = sdk.Call
		case 'r':
			a.Kind = sdk.Raise
			a.To, _ = strconv.Atoi(m[1:])
		}
		if err := sdk.PlayRing(h, a); err != nil {
			t.Fatalf("%s: %v", m, err)
		}
	}
	s := sdk.RingState(h, 1, h.ToAct(), 100, rand.New(rand.NewPCG(1, 2)))
	return NewSpot(s, nil, nil)
}

func TestSpotWords(t *testing.T) {
	for _, c := range []struct {
		moves     string
		position  string
		action    string // the action words, sorted
		limpers   int
		callers   int
		opener    string
		heroWas   string
		aggressor string
		villain   int
		inPos     bool
		prev      string // the prev words that hold, sorted
	}{
		{"", "UTG", "unopened", 0, 0, "", "", "", -1, false, ""},
		{"c", "HJ", "limped", 1, 0, "", "", "", -1, false, ""},
		{"r250 f c", "BTN", "open", 0, 1, "UTG", "", "", 3, true, ""},
		{"r250 r750", "CO", "3bet", 0, 0, "UTG", "", "", 4, true, ""}, // the CO speaks after the HJ
		{"r250 r750 f f f f", "UTG", "3bet", 0, 0, "UTG", "opener", "", 4, false, ""},
		{"c f f f f k", "BB", "unopened", 1, 0, "", "", "none", -1, false, "checked_through hero_checked"}, // UTG limps, BB checks: the flop
		// UTG opens, BB calls; flop.
		{"r250 f f f f c k", "UTG", "checked_to unopened", 0, 0, "UTG", "opener", "hero", -1, true, "hero_bet"},
		{"r250 f f f f c r300", "UTG", "bet donk", 0, 0, "UTG", "opener", "hero", 2, true, "hero_bet"},
		{"r250 f f f f c k r300", "BB", "bet cbet", 0, 0, "UTG", "caller", "villain", 3, false, "hero_called"},
		{"r250 f f f f c k r300 r1000", "UTG", "check_raise raise", 0, 0, "UTG", "opener", "hero", 2, true, "hero_bet"},
		{"r250 f f f f c r300 r900", "BB", "raise", 0, 0, "UTG", "caller", "villain", 3, false, "hero_called"}, // the hero's donk bet, raised: no check-raise
		// Turn after a checked-through flop.
		{"r250 f f f f c k k k", "UTG", "checked_to unopened", 0, 0, "UTG", "opener", "none", 3 - 4, true, "checked_through hero_checked"},
	} {
		sp := spotAfter(t, c.moves)
		got := []string{sp.Position, strings.Join(sortedKeys(sp.Action), " "), strconv.Itoa(sp.Limpers), strconv.Itoa(sp.Callers), sp.Opener, sp.HeroWas, sp.Aggressor, strconv.Itoa(sp.Villain), strconv.FormatBool(sp.InPosition), strings.Join(trueKeys(sp.Prev), " ")}
		want := []string{c.position, c.action, strconv.Itoa(c.limpers), strconv.Itoa(c.callers), c.opener, c.heroWas, c.aggressor, strconv.Itoa(c.villain), strconv.FormatBool(c.inPos), c.prev}
		if !slices.Equal(got, want) {
			t.Errorf("after %q:\n got %q\nwant %q", c.moves, got, want)
		}
	}
}

func trueKeys(m map[string]bool) []string {
	var out []string
	for _, k := range sortedKeys(m) {
		if m[k] {
			out = append(out, k)
		}
	}
	return out
}

func TestSpotNumbers(t *testing.T) {
	// UTG opens to 250, BB calls (pot 550); flop BB bets 200 into it.
	sp := spotAfter(t, "r250 f f f f c r200")
	for _, c := range []struct {
		name      string
		got, want float64
	}{
		{"pot", sp.Pot, 7.5},
		{"call", sp.Call, 2},
		{"price", sp.Price, 2.0 / 9.5},
		{"mdf", sp.MDF, 5.5 / 7.5},
		{"bet", sp.Bet, 2 / 5.5},
		{"effective", sp.Effective, 97.5},
		{"spr", sp.SPR, 97.5 / 7.5},
		{"implied", sp.Implied, 97.5 / 2},
		{"size", sp.SizeBB, 2},
	} {
		if d := c.got - c.want; d > 1e-9 || d < -1e-9 {
			t.Errorf("%s = %v, want %v", c.name, c.got, c.want)
		}
	}
}

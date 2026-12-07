package rules

import (
	"math"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// holds reports whether when (a YAML mapping) holds in sp.
func holds(t *testing.T, when string, sp *Spot) bool {
	t.Helper()
	b := book(t, "labels:\n  loose: {vpip: \"> 50% min 2\"}\nrules:\n  - name: r\n    when: "+when+"\n    play: call\n")
	for _, c := range b.Rules[0].When {
		if !c.Match(sp) {
			return false
		}
	}
	return true
}

// The hand's earlier streets: the hero's line on each, each street's first
// bet against the pot it began with, and how the pot was raised before the
// flop.
func TestSpotLineAndPotType(t *testing.T) {
	// UTG opens to 250, BB calls (pot 550 at the flop); the BB checks,
	// UTG bets 150, the BB calls; turn: the BB to act.
	sp := spotAfter(t, "r250 f f f f c k r150 c")
	if got := strings.Join(trueKeys(sp.Line), " "); got != "hero_called_flop hero_checked_flop" {
		t.Errorf("line %q", got)
	}
	if sp.PotType != "single_raised" || math.Abs(sp.StreetBet[sdk.Flop]-150.0/550) > 1e-9 || !math.IsNaN(sp.StreetBet[sdk.Turn]) {
		t.Errorf("pot %s, street bets %v", sp.PotType, sp.StreetBet)
	}
	for when, want := range map[string]bool{
		"{line: hero_called_flop}":                           true,
		"{line: hero_bet_flop}":                              false,
		"{line: \"hero_checked_flop and hero_called_flop\"}": true,
		"{flop_bet: small}":                                  true,
		"{flop_bet: \"> 30%\"}":                              false,
		"{turn_bet: small}":                                  false, // the turn has not been bet
		"{pot_type: single_raised}":                          true,
	} {
		if got := holds(t, when, sp); got != want {
			t.Errorf("%s: %v, want %v", when, got, want)
		}
	}
	// Both check the turn: the river.
	sp = spotAfter(t, "r250 f f f f c k r150 c k k")
	if got := strings.Join(trueKeys(sp.Line), " "); got != "checked_through_turn hero_called_flop hero_checked_flop hero_checked_turn" {
		t.Errorf("river line %q", got)
	}
	for moves, want := range map[string]string{"r250 r750 f f f f c": "3bet", "c f f f f k": "limped", "r250 r750 f f f f r2000": "4bet", "": "limped"} {
		if got := spotAfter(t, moves).PotType; got != want {
			t.Errorf("after %q: pot_type %s, want %s", moves, got, want)
		}
	}
}

// A number condition may be a list: any of its comparisons holds.
func TestNumberLists(t *testing.T) {
	for moves, want := range map[string]bool{"c": true, "c c": true, "c c c": false, "": false} {
		if got := holds(t, "{limpers: [1, 2]}", spotAfter(t, moves)); got != want {
			t.Errorf("limpers [1, 2] after %q: %v", moves, got)
		}
	}
	if !holds(t, "{callers: [\">= 2\", 0]}", spotAfter(t, "r250")) {
		t.Error("callers [>= 2, 0] with no caller")
	}
}

// Stat and label conditions read the villain, every player behind, or the
// player in a position.
func TestScopes(t *testing.T) {
	sp := spotAfter(t, "r250") // the HJ (4) faces UTG's open: CO, BTN, SB, BB behind
	sp.Stats = NewStats()
	for range 2 {
		for _, seat := range []int{5, 0, 1, 2} {
			sp.Stats.count(seat, "vpip", seat != 2)
		}
		sp.Stats.count(2, "3bet", true)
		sp.Stats.count(3, "vpip", true)
	}
	for when, want := range map[string]bool{
		"{bb.3bet: \"> 50% min 2\"}":      true,
		"{bb.3bet: \"> 50% min 3\"}":      false, // two chances
		"{sb.3bet: \"> 50% min 2\"}":      false, // no chances
		"{behind.vpip: \"> 50% min 2\"}":  false, // the BB is tight
		"{behind: loose}":                 false,
		"{btn: loose}":                    true,
		"{villain: loose}":                true, // UTG
		"{villain.vpip: \"> 50% min 2\"}": true,
		"{utg.vpip: \"> 50% min 2\"}":     true,
		"{hj: any}":                       false, // the hero's own seat
		"{behind: any}":                   true,
	} {
		if got := holds(t, when, sp); got != want {
			t.Errorf("%s: %v, want %v", when, got, want)
		}
	}
	// UTG opens, the HJ, CO and BTN fold: the SB has only the BB behind.
	sp = spotAfter(t, "r250 f f f")
	sp.Stats = NewStats()
	sp.Stats.count(2, "vpip", true)
	sp.Stats.count(2, "vpip", true)
	if !holds(t, "{behind: loose}", sp) || !holds(t, "{behind.vpip: \"> 50% min 2\"}", sp) {
		t.Error("the SB: the BB alone behind, loose")
	}
	// After the flop the order changes: UTG opens, the BTN and BB call;
	// the BB speaks first on the flop, with UTG and the BTN behind.
	sp = spotAfter(t, "r250 f f c f c")
	sp.Stats = NewStats()
	for range 2 {
		sp.Stats.count(3, "vpip", true)
		sp.Stats.count(0, "vpip", true)
	}
	if sp.Street != "flop" || sp.Position != "BB" || !holds(t, "{behind: loose}", sp) {
		t.Error("the BB on the flop: UTG and the BTN behind, both loose")
	}
	// Last to act: nobody behind, and a scope with no one never holds.
	sp = spotAfter(t, "r250 f f f f")
	if holds(t, "{behind: any}", sp) || !holds(t, "{behind: none}", sp) || holds(t, "{behind.vpip: \"> 0% min 1\"}", sp) {
		t.Error("the BB has nobody behind")
	}
}

func TestNewStats(t *testing.T) {
	const hero = 0
	st := NewStats()
	pre, flop, turn, river := sdk.Preflop, sdk.Flop, sdk.Turn, sdk.River
	// Seat 3 opens, 4 3-bets, 3 4-bets, 4 calls. Flop: 3 bets, 4 calls.
	// Turn: 3 bets again, 4 calls. River: 3 bets, 4 folds.
	st.countHand([]sdk.Event{
		ev(3, pre, sdk.Raise), ev(4, pre, sdk.Raise), ev(5, pre, sdk.Fold), ev(hero, pre, sdk.Fold), ev(1, pre, sdk.Fold), ev(2, pre, sdk.Fold),
		ev(3, pre, sdk.Raise), ev(4, pre, sdk.Call),
		ev(3, flop, sdk.Raise), ev(4, flop, sdk.Call),
		ev(3, turn, sdk.Raise), ev(4, turn, sdk.Call),
		ev(3, river, sdk.Raise), ev(4, river, sdk.Fold),
	}, hero)
	// Another: 1 opens, 2 3-bets, 1 calls (no 4-bet: no fold_to_4bet
	// chance). 2 bets the flop, then checks the turn; 1 bets the river.
	st.countHand([]sdk.Event{
		ev(1, pre, sdk.Raise), ev(2, pre, sdk.Raise), ev(1, pre, sdk.Call),
		ev(1, flop, sdk.Check), ev(2, flop, sdk.Raise), ev(1, flop, sdk.Call),
		ev(1, turn, sdk.Check), ev(2, turn, sdk.Check),
		ev(1, river, sdk.Raise), ev(2, river, sdk.Call),
	}, hero)
	// A third: 3 bets the flop, 4 and 5 call; 4 leads the turn, 5 folds
	// (not to a barrel: no fold_to_barrel chance for 5).
	st.countHand([]sdk.Event{
		ev(3, pre, sdk.Raise), ev(4, pre, sdk.Call), ev(5, pre, sdk.Call),
		ev(3, flop, sdk.Raise), ev(4, flop, sdk.Call), ev(5, flop, sdk.Call),
		ev(4, turn, sdk.Raise), ev(5, turn, sdk.Fold), ev(3, turn, sdk.Fold),
	}, hero)
	for _, c := range []struct {
		seat     int
		stat     string
		yes, off int
	}{
		{4, "fold_to_4bet", 0, 1}, {3, "fold_to_4bet", 0, 0},
		{3, "barrel", 1, 1}, {4, "fold_to_barrel", 0, 1}, {5, "fold_to_barrel", 0, 0}, {4, "fold_to_river_bet", 1, 1},
		{2, "barrel", 0, 1}, {1, "fold_to_barrel", 0, 0}, {2, "fold_to_river_bet", 0, 1}, {2, "fold_to_4bet", 0, 0},
	} {
		got, _ := st.Get(c.seat, c.stat)
		if got != (Count{Yes: c.yes, Of: c.off}) {
			t.Errorf("seat %d %s: %+v, want %d/%d", c.seat, c.stat, got, c.yes, c.off)
		}
	}
}

func TestNewHandWords(t *testing.T) {
	for _, c := range []struct {
		hole, board string
		word        string
		want        bool
	}{
		{"6s 6d", "Kh 9c 8d", "underpair", true},
		{"Ts Td", "Kh 9c 8d", "underpair", false}, // between the board's cards
		{"Ah 3h", "Kh 9h 4h", "nut_flush", true},
		{"Qh 3h", "Kh 9h 4h", "nut_flush", false},
		{"Qh 3h", "Ah Kh 4h", "nut_flush", true},
		{"Qh 3c", "Ah Kh 4h 9h", "nut_flush", true}, // the best heart left
		{"As 5d", "Kh 9c 8d", "ace_high", true},
		{"As 9d", "Kh 9c 8d", "ace_high", false}, // a pair
		{"Ks Qd", "Jh 9c 8d", "ace_high", false},
	} {
		h := Classify(holeCards(t, c.hole), parseCards(t, c.board))
		if got := postflopWords[c.word](h); got != c.want {
			t.Errorf("%s on %s: %s %v, want %v", c.hole, c.board, c.word, got, c.want)
		}
	}
	for _, c := range []struct {
		hole, word string
		want       bool
	}{
		{"Ks 7d", "king_x", true}, {"Ks Kd", "king_x", false}, {"As Kd", "king_x", false},
		{"9s 6s", "two_gapper", true}, {"9s 7d", "one_gapper", true}, {"9s 7d", "two_gapper", false},
	} {
		if got := startingGroups[c.word](StartingOf(holeCards(t, c.hole))); got != c.want {
			t.Errorf("%s: %s %v, want %v", c.hole, c.word, got, c.want)
		}
	}
}

// A flat addition moves a size by big blinds, once.
func TestFlatAddition(t *testing.T) {
	sp := spotAfter(t, "r250 f f f f") // the BB faces 250
	pot := book(t, "rules:\n  - name: r\n    play: raise pot\n").Decide(sp).Action.To
	for row, want := range map[string]int{"raise pot +1bb": pot + 100, "raise pot -1bb": pot - 100, "raise 3x +1bb/caller +0.5bb": 750 + 50} {
		if got := book(t, "rules:\n  - name: r\n    play: "+row+"\n").Decide(sp).Action.To; got != want {
			t.Errorf("%s: to %d, want %d", row, got, want)
		}
	}
	if _, err := Parse("f.yaml", []byte("rules:\n  - name: r\n    play: raise pot +1x\n")); err == nil || !strings.Contains(err.Error(), "a flat addition is in big blinds") {
		t.Errorf("+1x: %v", err)
	}
}

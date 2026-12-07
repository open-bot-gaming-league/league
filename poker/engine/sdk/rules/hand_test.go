package rules

import (
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func parseCards(t *testing.T, s string) []sdk.Card {
	t.Helper()
	var out []sdk.Card
	for _, f := range strings.Fields(s) {
		c, err := sdk.ParseCard(f)
		if err != nil {
			t.Fatal(err)
		}
		out = append(out, c)
	}
	return out
}

func holeCards(t *testing.T, s string) [2]sdk.Card {
	cs := parseCards(t, s)
	return [2]sdk.Card{cs[0], cs[1]}
}

func TestClassifyMade(t *testing.T) {
	for _, c := range []struct {
		hole, board string
		made        Made
		kicker      Kicker
	}{
		{"As Kd", "Ah 7c 2d", TopPair, TopKicker},
		{"Ks Qd", "Kh 7c 2d", TopPair, GoodKicker},  // the ace is the only better kicker
		{"Ks Jd", "Kh 7c 2d", TopPair, GoodKicker},  // third best
		{"Ks Td", "Kh 7c 2d", TopPair, WeakKicker},  // fourth
		{"Ks Qd", "Kh Ac 2d", MiddlePair, NoKicker}, // pairs the second rank
		{"Ah Qd", "Kh Ac 2d", TopPair, TopKicker},   // the king is on the board: the queen is the best kicker
		{"7s 6d", "Kh 7c 2d", MiddlePair, NoKicker},
		{"5s 5d", "Kh Kc Kd", WeakPair, NoKicker},  // the board's trips are not yours
		{"As Ad", "Kh Kc Kd", FullHouse, NoKicker}, // kings full of aces: only quads beat it
		{"5s 5d", "2h 2c 2d", FullHouse, NoKicker}, // above the board's trips: a real full house
		{"2s 6d", "Kh 7c 2d", WeakPair, NoKicker},
		{"Qs Qd", "Jh 7c 2d", Overpair, NoKicker},
		{"9s 9d", "Jh 7c 2d", MiddlePair, NoKicker}, // between the top two
		{"5s 5d", "Jh 7c 2d", WeakPair, NoKicker},
		{"7s 7d", "Jh 7c 2d", Set, NoKicker},
		{"Js 7d", "Jh 7c 2d", TwoPair, NoKicker},
		{"Js 3d", "Jh Jc 2d", Trips, NoKicker},
		{"As 3d", "Jh Jc 2d", HighCard, NoKicker},  // the pair is the board's
		{"Ks Qd", "Kh 7c 7d", TopPair, GoodKicker}, // top pair on a paired board
		{"9s 8d", "7h 6c 5d", Straight, NoKicker},
		{"As 3s", "Ks 7s 2s", Flush, NoKicker},
		{"7s 7d", "7h Jc Jd", FullHouse, NoKicker},
		{"Ah Kd", "9s Ts Js Qs 2h", Straight, NoKicker}, // the ace makes the top straight
		{"2c 3d", "9s Ts Js Qs Ks", HighCard, NoKicker}, // the board plays
		{"Ac 3d", "9h 9s 9c 9d Ks", HighCard, NoKicker}, // quads on the board are the board's
		{"8s 7s", "9s Ts Js 2h", StraightFlush, NoKicker},
	} {
		h := Classify(holeCards(t, c.hole), parseCards(t, c.board))
		if h.Made != c.made || h.Kicker != c.kicker {
			t.Errorf("%s on %s: %v %v, want %v %v", c.hole, c.board, h.Made, h.Kicker, c.made, c.kicker)
		}
	}
}

func TestClassifyDraws(t *testing.T) {
	type d struct {
		fd, nfd, oesd, gut, bdf, bds bool
		over, outs                   int
	}
	for _, c := range []struct {
		hole, board string
		want        d
	}{
		{"As 5s", "Ks 7s 2d", d{fd: true, nfd: true, bds: true, over: 1, outs: 9}}, // A-2-5: a backdoor wheel,
		{"Qs 5s", "Ks 7s 2d", d{fd: true, outs: 9}},                                // the ace is missing: not the nut draw
		{"9h 8d", "7c 6s 2d", d{oesd: true, over: 2, outs: 8}},
		{"9h 8d", "Jc 7s 2d", d{gut: true, bds: false, outs: 4}},
		{"9s 8s", "7s 6s 2d", d{fd: true, oesd: true, over: 2, outs: 15}},
		{"Ah Kd", "7c 6s 2d", d{over: 2, bds: false}},
		{"Ah Kh", "7h 6s 2d", d{bdf: true, over: 2}},
		{"Ah Kd", "Qc Ts 2d", d{gut: true, over: 2, outs: 4}},
		{"9h 8d", "Tc 4s 2d", d{bds: true}},
		{"Ah Kd", "7c 6s 2d 3h 9s", d{over: 2}}, // river: no draws
	} {
		h := Classify(holeCards(t, c.hole), parseCards(t, c.board))
		got := d{h.FlushDraw, h.NutFlushDraw, h.OESD, h.Gutshot, h.BackdoorFlush, h.BackdoorStraight, h.Overcards, h.Outs}
		if got != c.want {
			t.Errorf("%s on %s: %+v, want %+v", c.hole, c.board, got, c.want)
		}
	}
	if h := Classify(holeCards(t, "Ah Kd"), parseCards(t, "7c 6s 2d")); !h.Air() {
		t.Errorf("AK on 762: Air() false, want true")
	}
	if h := Classify(holeCards(t, "9s 8s"), parseCards(t, "7s 6s 2d")); !h.ComboDraw() {
		t.Errorf("98s on 7s6s2d: ComboDraw() false, want true")
	}
}

func TestBlockers(t *testing.T) {
	for _, c := range []struct {
		hole, board         string
		flush, nut, topPair bool
	}{
		{"As 3d", "Ks 7s 2s", true, true, false},
		{"Qs 3d", "Ks 7s 2s", true, false, false},
		{"Ah Kd", "Ks 7s 2s", false, false, true},
		{"Ks 3d", "As 7s 2d", true, true, false},   // the ace is on the board: the king is the best missing
		{"As 3d", "Kh 7s 2d", false, false, false}, // rainbow: no flush suit
	} {
		h := Classify(holeCards(t, c.hole), parseCards(t, c.board))
		if h.FlushBlocker != c.flush || h.NutFlushBlocker != c.nut || h.TopPairBlocker != c.topPair {
			t.Errorf("%s on %s: flush %v nut %v top pair %v, want %v %v %v", c.hole, c.board, h.FlushBlocker, h.NutFlushBlocker, h.TopPairBlocker, c.flush, c.nut, c.topPair)
		}
	}
}

func TestBoardWords(t *testing.T) {
	for _, c := range []struct {
		board string
		want  []string
	}{
		{"Kh 8c 4d", []string{"rainbow", "dry", "high"}},
		{"Kh 8h 4d", []string{"two_tone", "wet", "high"}},
		{"7h 6c 5d", []string{"rainbow", "connected", "wet", "low"}},
		{"Ah 7h 2h", []string{"monotone", "wet", "high", "ace_high"}},
		{"Kh Kc 4d", []string{"paired", "rainbow", "dry", "high"}},
		{"Kh 8c 4d As", []string{"rainbow", "dry", "high", "ace_high", "new_overcard"}},
		{"Kh 8c 4d 4c", []string{"paired", "two_tone", "wet", "high", "new_pairs_board"}},
		{"Kh 8c 4d 2d", []string{"two_tone", "wet", "high", "new_blank"}},
		{"Kh 8d 4d 2d", []string{"monotone", "wet", "high", "new_flush_card"}},
		{"Kh 8c 4d 6s", []string{"rainbow", "connected", "wet", "high", "new_straight_card"}},
	} {
		got := strings.Join(boardWords(BoardOf(parseCards(t, c.board))), " ")
		if got != strings.Join(c.want, " ") {
			t.Errorf("%s: %s, want %s", c.board, got, strings.Join(c.want, " "))
		}
	}
}

func TestPreflopRanking(t *testing.T) {
	aa := Starting{Hi: sdk.Ace, Lo: sdk.Ace}
	if got := aa.Top(); got != 6.0/1326 {
		t.Errorf("AA Top %v, want 6/1326", got)
	}
	worst := Starting{Hi: sdk.Three, Lo: sdk.Two}
	if got := worst.Top(); got != 1 {
		t.Errorf("32o Top %v, want 1", got)
	}
	// Equity against a random hand: the published values to about 0.001.
	for name, want := range map[string]float64{"AA": 0.852, "72o": 0.346, "AKs": 0.670, "22": 0.503} {
		hs, _ := parseStarting(name)
		if got := hs[0].Equity(); got < want-0.0015 || got > want+0.0015 {
			t.Errorf("%s equity %.4f, want %.3f", name, got, want)
		}
	}
	if n := len(rankOrder); n != 169 {
		t.Fatalf("%d starting hands, want 169", n)
	}
}

func TestParseRange(t *testing.T) {
	for _, c := range []struct {
		in string
		n  int
	}{
		{"55+", 10},
		{"A2s+", 12},
		{"K9o+", 4},
		{"22-44", 3},
		{"A2s-A5s", 4},
		{"AK", 2},
		{"QQ+, AKs, AKo", 5},
	} {
		got, err := ParseRange(c.in)
		if err != nil || len(got) != c.n {
			t.Errorf("%q: %d hands, %v; want %d", c.in, len(got), err, c.n)
		}
	}
	for _, bad := range []string{"AAs", "AX", "22-A5s", "A", ""} {
		if _, err := ParseRange(bad); err == nil {
			t.Errorf("%q parsed; want an error", bad)
		}
	}
}

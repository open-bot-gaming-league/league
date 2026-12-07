package rules

import (
	"fmt"
	"strconv"
	"strings"

	"go.yaml.in/yaml/v3"
)

// postflopWords are the hand words after the flop, with what they mean.
var postflopWords = map[string]func(Hand) bool{
	"one_pair":             func(h Hand) bool { return h.Made >= WeakPair && h.Made <= Overpair },
	"made":                 func(h Hand) bool { return h.Made >= WeakPair },
	"strong":               func(h Hand) bool { return h.Made >= TwoPair },
	"top_pair_top_kicker":  func(h Hand) bool { return h.Made == TopPair && h.Kicker == TopKicker },
	"top_pair_good_kicker": func(h Hand) bool { return h.Made == TopPair && h.Kicker == GoodKicker },
	"top_pair_weak_kicker": func(h Hand) bool { return h.Made == TopPair && h.Kicker == WeakKicker },
	"draw":                 Hand.Draw,
	"flush_draw":           func(h Hand) bool { return h.FlushDraw },
	"nut_flush_draw":       func(h Hand) bool { return h.NutFlushDraw },
	"straight_draw":        func(h Hand) bool { return h.OESD || h.Gutshot },
	"oesd":                 func(h Hand) bool { return h.OESD },
	"gutshot":              func(h Hand) bool { return h.Gutshot },
	"combo_draw":           Hand.ComboDraw,
	"backdoor_flush":       func(h Hand) bool { return h.BackdoorFlush },
	"backdoor_straight":    func(h Hand) bool { return h.BackdoorStraight },
	"backdoor":             func(h Hand) bool { return h.BackdoorFlush || h.BackdoorStraight },
	"overcards":            func(h Hand) bool { return h.Overcards == 2 },
	"overcard":             func(h Hand) bool { return h.Overcards == 1 },
	"air":                  Hand.Air,
	"flush_blocker":        func(h Hand) bool { return h.FlushBlocker },
	"nut_flush_blocker":    func(h Hand) bool { return h.NutFlushBlocker },
	"top_pair_blocker":     func(h Hand) bool { return h.TopPairBlocker },
	"underpair":            func(h Hand) bool { return h.Underpair },
	"nut_flush":            func(h Hand) bool { return h.NutFlush },
	"ace_high":             func(h Hand) bool { return h.AceHigh },
}

func init() {
	for m := HighCard; m <= StraightFlush; m++ {
		postflopWords[m.String()] = func(h Hand) bool { return h.Made == m }
	}
}

// handWords lists every hand word, for error messages.
func handWords() string {
	return "before the flop: top N%, N-M% (a band of the ranking), hands and ranges (AKs, 77, 55+, A2s-A5s, \"QQ+, AK\"), or " +
		strings.Join(sortedKeys(startingGroups), ", ") + "; after the flop: " + strings.Join(sortedKeys(postflopWords), ", ")
}

// handTerm reads one hand word. A preflop word never holds after the
// flop, and the other way round.
func (p *parser) handTerm(n *yaml.Node, t string) (func(*Spot) bool, bool) {
	pre := func(f func(Starting) bool) func(*Spot) bool {
		return func(sp *Spot) bool { return sp.State.Round == 0 && f(sp.Starting) }
	}
	if f, ok := startingGroups[t]; ok {
		return pre(f), true
	}
	if f, ok := postflopWords[t]; ok {
		return func(sp *Spot) bool { return sp.State.Round > 0 && f(sp.Hand) }, true
	}
	if rest, ok := strings.CutPrefix(t, "top "); ok {
		x, err := share(rest)
		if err != nil {
			p.fail(n, "hand %q: %v", t, err)
			return nil, false
		}
		return pre(func(h Starting) bool { return h.Top() <= x+1e-9 }), true
	}
	if a, b, ok := strings.Cut(t, "-"); ok && strings.HasSuffix(b, "%") {
		lo, err1 := share(a + "%")
		hi, err2 := share(b)
		if err1 != nil || err2 != nil || lo >= hi {
			p.fail(n, "hand %q: a band is two percents, low first, like 5-20%%", t)
			return nil, false
		}
		return pre(func(h Starting) bool { return h.Top() > lo+1e-9 && h.Top() <= hi+1e-9 }), true
	}
	if strings.Contains(t, "%") {
		p.fail(n, "hand %q: a share of hands is written \"top 16%%\" or a band \"5-20%%\"", t)
		return nil, false
	}
	hs, err := ParseRange(t)
	if err != nil {
		if hint := suggest(t, append(sortedKeys(startingGroups), sortedKeys(postflopWords)...)); hint != "" {
			p.fail(n, "hand %q is not a hand word%s. Hand words are %s", t, hint, handWords())
			return nil, false
		}
		hint := ""
		if strings.Contains(t, ",") {
			hint = " (several words are a YAML list: [top_pair, flush_draw])"
		}
		p.fail(n, "hand %q is not a hand word or range: %v%s. Hand words are %s", t, err, hint, handWords())
		return nil, false
	}
	return pre(func(h Starting) bool { return hs[h] }), true
}

// share reads "16%" as 0.16.
func share(s string) (float64, error) {
	s = strings.TrimSpace(s)
	if !strings.HasSuffix(s, "%") {
		return 0, fmt.Errorf("%q: write a percent, like 16%%", s)
	}
	x, err := strconv.ParseFloat(strings.TrimSpace(strings.TrimSuffix(s, "%")), 64)
	if err != nil || x <= 0 || x > 100 {
		return 0, fmt.Errorf("%q is not a percent above 0 and at most 100", s)
	}
	return x / 100, nil
}

package rules

import (
	"fmt"
	"sort"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Starting is one of the 169 kinds of starting hand: a pair ("77"), a
// suited hand ("AKs") or an offsuit one ("T9o"). Hi and Lo are ranks
// (sdk.Two to sdk.Ace), Hi >= Lo.
type Starting struct {
	Hi, Lo int
	Suited bool
}

const rankChars = "23456789TJQKA"

// StartingOf is the kind of starting hand two hole cards make.
func StartingOf(hole [2]sdk.Card) Starting {
	a, b := hole[0].Rank(), hole[1].Rank()
	if a < b {
		a, b = b, a
	}
	return Starting{Hi: a, Lo: b, Suited: a != b && hole[0].Suit() == hole[1].Suit()}
}

// Pair reports whether the hand is a pocket pair.
func (h Starting) Pair() bool { return h.Hi == h.Lo }

// String is the hand's usual name: "77", "AKs", "T9o".
func (h Starting) String() string {
	s := string(rankChars[h.Hi]) + string(rankChars[h.Lo])
	switch {
	case h.Pair():
		return s
	case h.Suited:
		return s + "s"
	}
	return s + "o"
}

// Combos is how many two-card holdings make the hand: 6 for a pair, 4
// suited, 12 offsuit.
func (h Starting) Combos() int {
	switch {
	case h.Pair():
		return 6
	case h.Suited:
		return 4
	}
	return 12
}

// index is the hand's place in startingEquity: pairs 0-12 by rank, then
// suited hands, then offsuit hands, each by (Hi, Lo).
func (h Starting) index() int {
	if h.Pair() {
		return h.Hi
	}
	i := 13 + h.Hi*(h.Hi-1)/2 + h.Lo
	if !h.Suited {
		i += 78
	}
	return i
}

// allStarting is the 169 kinds, in index order.
var allStarting = func() []Starting {
	hs := make([]Starting, 169)
	for r := sdk.Two; r <= sdk.Ace; r++ {
		hs[Starting{Hi: r, Lo: r}.index()] = Starting{Hi: r, Lo: r}
		for lo := sdk.Two; lo < r; lo++ {
			for _, suited := range []bool{true, false} {
				h := Starting{Hi: r, Lo: lo, Suited: suited}
				hs[h.index()] = h
			}
		}
	}
	return hs
}()

// Equity is the hand's share of pots against one random hand with the
// whole board to come (ties count half): the measure the preflop ranking
// uses.
func (h Starting) Equity() float64 { return startingEquity[h.index()] }

// rankOrder is the 169 kinds, best first by Equity; topShare[i] is the
// share of all 1326 holdings in rankOrder[:i+1].
var rankOrder, topShare = func() ([]Starting, []float64) {
	order := append([]Starting(nil), allStarting...)
	sort.SliceStable(order, func(i, j int) bool { return order[i].Equity() > order[j].Equity() })
	share := make([]float64, len(order))
	n := 0
	for i, h := range order {
		n += h.Combos()
		share[i] = float64(n) / 1326
	}
	return order, share
}()

// Top is the share of all holdings at least as good as h in the
// preflop ranking, h's own included: AA is 0.45% (6 of 1326), the
// worst hand 100%. "top 16%" holds the hands whose Top is at most 16%.
func (h Starting) Top() float64 {
	for i, x := range rankOrder {
		if x == h {
			return topShare[i]
		}
	}
	panic("rules: not a starting hand: " + h.String())
}

// parseStarting reads one hand name: "77", "AKs", "T9o", or "AK" for both
// the suited and offsuit hand.
func parseStarting(s string) ([]Starting, error) {
	if len(s) < 2 || len(s) > 3 {
		return nil, fmt.Errorf("%q is not a hand: write it like 77, AKs, T9o or AK", s)
	}
	hi, lo := strings.IndexByte(rankChars, upper(s[0])), strings.IndexByte(rankChars, upper(s[1]))
	if hi < 0 || lo < 0 {
		return nil, fmt.Errorf("%q is not a hand: ranks are %s", s, rankChars)
	}
	if hi < lo {
		hi, lo = lo, hi
	}
	if hi == lo {
		if len(s) == 3 {
			return nil, fmt.Errorf("%q: a pair is neither suited nor offsuit; write %s", s, s[:2])
		}
		return []Starting{{Hi: hi, Lo: lo}}, nil
	}
	if len(s) == 2 {
		return []Starting{{Hi: hi, Lo: lo, Suited: true}, {Hi: hi, Lo: lo}}, nil
	}
	switch s[2] {
	case 's', 'S':
		return []Starting{{Hi: hi, Lo: lo, Suited: true}}, nil
	case 'o', 'O':
		return []Starting{{Hi: hi, Lo: lo}}, nil
	}
	return nil, fmt.Errorf("%q: the third letter is s (suited) or o (offsuit)", s)
}

func upper(b byte) byte {
	if b >= 'a' && b <= 'z' {
		return b - 'a' + 'A'
	}
	return b
}

// ParseRange reads hand-range notation, the form pros print ranges in:
// a comma-separated list of hands ("AKs", "77", "AK"), a plus for
// "this and better" ("55+" is 55 to AA, "A2s+" is A2s to AKs, "K9o+" is
// K9o to KQo) and a dash for a span ("22-66", "A2s-A5s").
func ParseRange(s string) (map[Starting]bool, error) {
	out := map[Starting]bool{}
	for _, part := range strings.Split(s, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		hs, err := parseRangePart(part)
		if err != nil {
			return nil, err
		}
		for _, h := range hs {
			out[h] = true
		}
	}
	if len(out) == 0 {
		return nil, fmt.Errorf("%q names no hands", s)
	}
	return out, nil
}

func parseRangePart(p string) ([]Starting, error) {
	if lo, hi, ok := strings.Cut(p, "-"); ok {
		a, err := parseStarting(strings.TrimSpace(lo))
		if err != nil {
			return nil, err
		}
		b, err := parseStarting(strings.TrimSpace(hi))
		if err != nil {
			return nil, err
		}
		if len(a) != len(b) || a[0].Suited != b[0].Suited || a[0].Pair() != b[0].Pair() || (!a[0].Pair() && a[0].Hi != b[0].Hi) {
			return nil, fmt.Errorf("%q: a span joins two pairs (22-66) or two hands with the same top card (A2s-A5s)", p)
		}
		var out []Starting
		for _, h := range a {
			from, to := h.Lo, b[0].Lo
			if from > to {
				from, to = to, from
			}
			for r := from; r <= to; r++ {
				x := h
				x.Lo = r
				if h.Pair() {
					x.Hi = r
				}
				out = append(out, x)
			}
		}
		return out, nil
	}
	plus := strings.HasSuffix(p, "+")
	hs, err := parseStarting(strings.TrimSuffix(p, "+"))
	if err != nil || !plus {
		return hs, err
	}
	var out []Starting
	for _, h := range hs {
		if h.Pair() {
			for r := h.Hi; r <= sdk.Ace; r++ {
				out = append(out, Starting{Hi: r, Lo: r})
			}
			continue
		}
		for r := h.Lo; r < h.Hi; r++ {
			x := h
			x.Lo = r
			out = append(out, x)
		}
	}
	return out, nil
}

// startingGroups are the named groups of starting hands a rule can use.
var startingGroups = map[string]func(Starting) bool{
	"pair":             Starting.Pair,
	"suited":           func(h Starting) bool { return h.Suited },
	"offsuit":          func(h Starting) bool { return !h.Pair() && !h.Suited },
	"suited_ace":       func(h Starting) bool { return h.Suited && h.Hi == sdk.Ace },
	"suited_king":      func(h Starting) bool { return h.Suited && h.Hi == sdk.King },
	"ace_x":            func(h Starting) bool { return !h.Pair() && h.Hi == sdk.Ace },
	"broadway":         func(h Starting) bool { return h.Lo >= sdk.Ten },
	"suited_broadway":  func(h Starting) bool { return h.Suited && h.Lo >= sdk.Ten },
	"offsuit_broadway": func(h Starting) bool { return !h.Suited && !h.Pair() && h.Lo >= sdk.Ten },
	"connector":        func(h Starting) bool { return !h.Pair() && (h.Hi-h.Lo == 1 || h.Hi == sdk.Ace && h.Lo == sdk.Two) },
	"suited_connector": func(h Starting) bool { return h.Suited && (h.Hi-h.Lo == 1 || h.Hi == sdk.Ace && h.Lo == sdk.Two) },
	"suited_gapper":    func(h Starting) bool { return h.Suited && h.Hi-h.Lo == 2 },
	"one_gapper":       func(h Starting) bool { return !h.Pair() && h.Hi-h.Lo == 2 },
	"two_gapper":       func(h Starting) bool { return !h.Pair() && h.Hi-h.Lo == 3 },
	"king_x":           func(h Starting) bool { return !h.Pair() && h.Hi == sdk.King },
	"small_pair":       func(h Starting) bool { return h.Pair() && h.Hi <= sdk.Six },
	"medium_pair":      func(h Starting) bool { return h.Pair() && h.Hi >= sdk.Seven && h.Hi <= sdk.Ten },
	"big_pair":         func(h Starting) bool { return h.Pair() && h.Hi >= sdk.Jack },
	"premium":          func(h Starting) bool { return h.Pair() && h.Hi >= sdk.Queen || h.Hi == sdk.Ace && h.Lo == sdk.King },
}

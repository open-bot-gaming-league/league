package rules

import (
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
	"unicode"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"go.yaml.in/yaml/v3"
)

// The words each word condition takes.
var condWords = map[string][]string{
	"street":           {"preflop", "flop", "turn", "river"},
	"position":         positions,
	"opener":           positions,
	"villain_position": positions,
	"action":           {"unopened", "limped", "open", "3bet", "4bet", "5bet", "bet", "raise", "reraise", "cbet", "donk", "check_raise", "checked_to"},
	"hero_was":         {"limper", "opener", "caller", "3bettor", "4bettor", "none"},
	"aggressor":        {"hero", "villain", "none"},
	"prev":             {"checked_through", "hero_checked", "hero_called", "hero_bet"},
	"pot_type":         {"limped", "single_raised", "3bet", "4bet"},
	"line":             lineWords(),
	"board":            {"paired", "trips", "rainbow", "two_tone", "monotone", "connected", "wet", "dry", "high", "low", "ace_high", "new_overcard", "new_flush_card", "new_straight_card", "new_pairs_board", "new_blank"},
}

var positions = []string{"UTG", "UTG1", "MP", "LJ", "HJ", "CO", "BTN", "SB", "BB"}

// The numbers a condition can compare, with how a Spot gives them.
var condNumbers = map[string]func(*Spot) float64{
	"players":   func(sp *Spot) float64 { return float64(sp.Players) },
	"limpers":   func(sp *Spot) float64 { return float64(sp.Limpers) },
	"callers":   func(sp *Spot) float64 { return float64(sp.Callers) },
	"pot":       func(sp *Spot) float64 { return sp.Pot },
	"call":      func(sp *Spot) float64 { return sp.Call },
	"effective": func(sp *Spot) float64 { return sp.Effective },
	"spr":       func(sp *Spot) float64 { return sp.SPR },
	"price":     func(sp *Spot) float64 { return sp.Price },
	"mdf":       func(sp *Spot) float64 { return sp.MDF },
	"implied":   func(sp *Spot) float64 { return sp.Implied },
	"bet":       func(sp *Spot) float64 { return sp.Bet },
	"size":      func(sp *Spot) float64 { return sp.SizeBB },
	"equity":    (*Spot).Equity,
	"outs":      func(sp *Spot) float64 { return float64(sp.Hand.Outs) },
	"flop_bet":  func(sp *Spot) float64 { return sp.StreetBet[sdk.Flop] },
	"turn_bet":  func(sp *Spot) float64 { return sp.StreetBet[sdk.Turn] },
}

// lineWords are the words of the line condition.
func lineWords() []string {
	var w []string
	for _, st := range []string{"flop", "turn"} {
		w = append(w, "checked_through_"+st)
		for _, m := range []string{"checked", "called", "bet"} {
			w = append(w, "hero_"+m+"_"+st)
		}
	}
	return w
}

// betBands are the words for the bet faced, as shares of the pot before it.
var betBands = map[string][2]float64{"small": {0, 0.40}, "medium": {0.40, 0.75}, "large": {0.75, 1.10}, "overbet": {1.10, math.Inf(1)}}

func condKeys() []string {
	ks := append(sortedKeys(condWords), sortedKeys(condNumbers)...)
	return append(ks, "hand", "in_position", "multiway", "villain, behind or a position (bb, sb, ...)", "villain.<stat>, behind.<stat>, bb.<stat>, ...")
}

// parseWhen reads a rule's conditions.
func (p *parser) parseWhen(n *yaml.Node) []Cond {
	if n.Kind != yaml.MappingNode {
		p.fail(n, "when: maps conditions to values, like  when: {street: preflop, position: BTN}")
		return nil
	}
	var cs []Cond
	for i := 0; i < len(n.Content); i += 2 {
		k, v := n.Content[i], n.Content[i+1]
		if c, ok := p.parseCond(k, v); ok {
			cs = append(cs, c)
		}
	}
	return cs
}

func (p *parser) parseCond(k, v *yaml.Node) (Cond, bool) {
	key := k.Value
	c := Cond{Key: key, Text: nodeText(v)}
	switch {
	case key == "hand":
		f, ok := p.parseItems(v, key, p.handTerm)
		c.match = f
		return c, ok
	case condWords[key] != nil:
		words := condWords[key]
		read := wordReader(key)
		f, ok := p.parseItems(v, key, func(n *yaml.Node, t string) (func(*Spot) bool, bool) {
			if !slices.Contains(words, t) {
				p.fail(n, "%s: %q is not a word for it%s; the words are %s", key, t, suggest(t, words), strings.Join(words, ", "))
				return nil, false
			}
			return func(sp *Spot) bool { return read(sp, t) }, true
		})
		c.match = f
		return c, ok
	case key == "in_position" || key == "multiway":
		want, err := strconv.ParseBool(v.Value)
		if v.Kind != yaml.ScalarNode || err != nil {
			p.fail(v, "%s is true or false, not %q", key, v.Value)
			return c, false
		}
		if key == "in_position" {
			c.match = func(sp *Spot) bool { return sp.InPosition == want }
		} else {
			c.match = func(sp *Spot) bool { return sp.Players >= 3 == want }
		}
		return c, true
	case condNumbers[key] != nil:
		// A number: a comparison, a list of them (any may hold), or for
		// the bet sizes a band.
		f, ok := p.parseItems(v, key, func(n *yaml.Node, t string) (func(*Spot) bool, bool) {
			if band, known := betBands[t]; known && (key == "bet" || key == "flop_bet" || key == "turn_bet") {
				get := condNumbers[key]
				return func(sp *Spot) bool { x := get(sp); return x >= band[0] && x < band[1] }, true
			}
			if t != "" && unicode.IsLetter(rune(t[0])) && (key == "bet" || key == "flop_bet" || key == "turn_bet") && condNumbers[t] == nil {
				p.fail(n, "%s: %q is not a band; the bands are small (under 40%% of the pot), medium (40-75%%), large (75-110%%), overbet; or compare a number, like \"> 0.5\"", key, t)
				return nil, false
			}
			f, err := compare(key, t)
			if err != nil {
				p.fail(n, "%s: %v", key, err)
				return nil, false
			}
			return f, true
		})
		c.match = f
		return c, ok
	case scopeOf(key) != "":
		return p.parseScope(k, v, key)
	case strings.Contains(key, ".") && scopeOf(key[:strings.Index(key, ".")]) != "":
		scope, stat, _ := strings.Cut(key, ".")
		sc, ok := p.parseStat(k, v, stat)
		c.match = func(sp *Spot) bool {
			seats := chairs(sp, scope)
			for _, seat := range seats {
				if !sc.holds(sp, seat) {
					return false
				}
			}
			return len(seats) > 0
		}
		return c, ok
	}
	p.fail(k, "unknown condition %q%s; the conditions are %s", key, suggest(key, condKeys()), strings.Join(condKeys(), ", "))
	return c, false
}

// nodeText is a value as written, for the trace.
func nodeText(n *yaml.Node) string {
	if n.Kind == yaml.ScalarNode {
		return n.Value
	}
	var parts []string
	for _, x := range n.Content {
		parts = append(parts, nodeText(x))
	}
	return "[" + strings.Join(parts, ", ") + "]"
}

// parseItems reads a value that is one item or a list of items (any of
// them may hold). An item is terms joined by " and " (all must hold),
// each maybe starting with "not ".
func (p *parser) parseItems(v *yaml.Node, key string, term func(*yaml.Node, string) (func(*Spot) bool, bool)) (func(*Spot) bool, bool) {
	var nodes []*yaml.Node
	switch v.Kind {
	case yaml.ScalarNode:
		nodes = []*yaml.Node{v}
	case yaml.SequenceNode:
		nodes = v.Content
	default:
		p.fail(v, "%s takes a word or a list of words", key)
		return nil, false
	}
	if len(nodes) == 0 {
		p.fail(v, "%s: an empty list never holds; leave the condition out to mean any", key)
		return nil, false
	}
	var items [][]func(*Spot) bool
	ok := true
	for _, n := range nodes {
		if n.Kind != yaml.ScalarNode {
			p.fail(n, "%s: a list item is a word, not a %s", key, map[yaml.Kind]string{yaml.MappingNode: "mapping", yaml.SequenceNode: "list"}[n.Kind])
			ok = false
			continue
		}
		var all []func(*Spot) bool
		for _, t := range strings.Split(n.Value, " and ") {
			t = strings.TrimSpace(t)
			neg := strings.HasPrefix(t, "not ")
			t = strings.TrimSpace(strings.TrimPrefix(t, "not "))
			f, good := term(n, t)
			if !good {
				ok = false
				continue
			}
			if neg {
				g := f
				f = func(sp *Spot) bool { return !g(sp) }
			}
			all = append(all, f)
		}
		items = append(items, all)
	}
	return func(sp *Spot) bool {
		for _, all := range items {
			holds := true
			for _, f := range all {
				if !f(sp) {
					holds = false
					break
				}
			}
			if holds {
				return true
			}
		}
		return false
	}, ok
}

// wordReader reads one word condition from a Spot.
func wordReader(key string) func(*Spot, string) bool {
	switch key {
	case "street":
		return func(sp *Spot, w string) bool { return sp.Street == w }
	case "position":
		return func(sp *Spot, w string) bool { return sp.Position == w }
	case "opener":
		return func(sp *Spot, w string) bool { return sp.Opener == w }
	case "villain_position":
		return func(sp *Spot, w string) bool {
			return sp.Villain >= 0 && positionOf(sp.Villain, sp.State.Button, len(sp.State.Seats)) == w
		}
	case "action":
		return func(sp *Spot, w string) bool { return sp.Action[w] }
	case "hero_was":
		return func(sp *Spot, w string) bool { return sp.HeroWas == w || w == "none" && sp.HeroWas == "" }
	case "aggressor":
		return func(sp *Spot, w string) bool { return sp.Aggressor == w }
	case "prev":
		return func(sp *Spot, w string) bool { return sp.Prev[w] }
	case "line":
		return func(sp *Spot, w string) bool { return sp.Line[w] }
	case "pot_type":
		return func(sp *Spot, w string) bool { return sp.PotType == w }
	case "board":
		return func(sp *Spot, w string) bool {
			return sp.State.Round > 0 && slices.Contains(boardWords(sp.Board), w)
		}
	}
	panic("rules: no reader for " + key)
}

// compare reads "> 0.3", ">= 30%", "< price", "2" (equal) for number key.
func compare(key, s string) (func(*Spot) bool, error) {
	s = strings.TrimSpace(s)
	op := "="
	for _, o := range []string{">=", "<=", "!=", ">", "<", "="} {
		if strings.HasPrefix(s, o) {
			op, s = o, strings.TrimSpace(s[len(o):])
			break
		}
	}
	get := condNumbers[key]
	var other func(*Spot) float64
	if f, ok := condNumbers[s]; ok {
		other = f
	} else {
		x, err := number(s)
		if err != nil {
			return nil, fmt.Errorf("%q%s: compare with a number (0.3, 30%%, 12bb) or another number's name (%s), like \"> 0.3\" or \"> price\"", s, suggest(s, sortedKeys(condNumbers)), strings.Join(sortedKeys(condNumbers), ", "))
		}
		other = func(*Spot) float64 { return x }
	}
	test := cmp(op)
	return func(sp *Spot) bool { return test(get(sp), other(sp)) }, nil
}

// cmp is op as a test; any test with NaN (a number that has no value
// here, such as the price with nothing to call) fails.
func cmp(op string) func(a, b float64) bool {
	switch op {
	case ">":
		return func(a, b float64) bool { return a > b }
	case ">=":
		return func(a, b float64) bool { return a >= b }
	case "<":
		return func(a, b float64) bool { return a < b }
	case "<=":
		return func(a, b float64) bool { return a <= b }
	case "!=":
		return func(a, b float64) bool { return a != b && !math.IsNaN(a) && !math.IsNaN(b) }
	}
	return func(a, b float64) bool { return math.Abs(a-b) < 1e-9 }
}

// number reads 0.3, 30% (0.3), 12bb (12), 12.
func number(s string) (float64, error) {
	scale := 1.0
	switch {
	case strings.HasSuffix(s, "%"):
		s, scale = strings.TrimSuffix(s, "%"), 0.01
	case strings.HasSuffix(s, "bb"):
		s = strings.TrimSuffix(s, "bb")
	}
	x, err := strconv.ParseFloat(strings.TrimSpace(s), 64)
	if err != nil || math.IsNaN(x) || math.IsInf(x, 0) {
		return 0, fmt.Errorf("%q is not a number", s)
	}
	return x * scale, nil
}

// statCond is "vpip > 40% min 30": a stat of the villain's chair, a
// test, and the chances it needs before it can hold (a hard minimum:
// below it the condition does not hold; no shrinking toward a prior).
type statCond struct {
	Stat string
	Op   string
	X    float64
	Min  int
	Text string
}

func (p *parser) parseStat(k, v *yaml.Node, stat string) (statCond, bool) {
	sc := statCond{Stat: stat, Text: v.Value}
	names := append(sortedKeys(statNames), "hands")
	if _, ok := statNames[stat]; !ok && stat != "hands" {
		p.fail(k, "%q is not a stat%s; the stats are %s", stat, suggest(stat, names), strings.Join(names, ", "))
		return sc, false
	}
	f := strings.Fields(v.Value)
	if v.Kind != yaml.ScalarNode || len(f) == 0 {
		p.fail(v, "%s: write a test and its minimum sample, like \"> 40%% min 30\"", stat)
		return sc, false
	}
	sc.Op = "="
	if o := f[0]; slices.Contains([]string{">", ">=", "<", "<=", "="}, o) {
		sc.Op, f = o, f[1:]
	} else if i := strings.IndexAny(o, "0123456789"); i > 0 {
		sc.Op, f[0] = o[:i], o[i:]
	}
	if !slices.Contains([]string{">", ">=", "<", "<=", "="}, sc.Op) || len(f) == 0 {
		p.fail(v, "%s %q: write a test and its minimum sample, like \"> 40%% min 30\"", stat, v.Value)
		return sc, false
	}
	x, err := number(f[0])
	if err != nil {
		p.fail(v, "%s %q: %v", stat, v.Value, err)
		return sc, false
	}
	sc.X = x
	if stat != "aggression" && stat != "hands" && !strings.HasSuffix(f[0], "%") && x > 1 {
		p.fail(v, "%s %q: a share is 0 to 1 or a percent; did you mean %s%%?", stat, v.Value, f[0])
		return sc, false
	}
	switch {
	case stat == "hands" && len(f) == 1:
		return sc, true // a count of hands needs no sample
	case len(f) == 3 && f[1] == "min":
		n, err := strconv.Atoi(f[2])
		if err != nil || n < 1 {
			p.fail(v, "%s %q: min is a whole number of chances, at least 1", stat, v.Value)
			return sc, false
		}
		sc.Min = n
		return sc, true
	}
	p.fail(v, "%s %q: a stat needs its minimum sample, like \"%s %s min 30\": below it the condition does not hold", stat, v.Value, sc.Op, f[0])
	return sc, false
}

// holds reports whether chair seat meets the condition: false with fewer
// chances than the minimum.
func (sc statCond) holds(sp *Spot, seat int) bool {
	if sp.Stats == nil {
		return false
	}
	c, hands := sp.Stats.Get(seat, sc.Stat)
	if sc.Stat == "hands" {
		return cmp(sc.Op)(float64(hands), sc.X)
	}
	return c.Of >= sc.Min && cmp(sc.Op)(c.Share(), sc.X)
}

// The scopes a label or stat condition reads: the villain, every player
// behind (still in the hand and acting after the hero on this street), or
// the player in a position (bb, sb, btn, ...) when it is not the hero's
// and that player is still in the hand.
func scopeOf(key string) string {
	switch {
	case key == "villain" || key == "behind":
		return key
	case strings.ToLower(key) == key && slices.Contains(positions, strings.ToUpper(key)):
		return key
	}
	return ""
}

// chairs is the chairs a scope names in a spot (none: the condition does
// not hold).
func chairs(sp *Spot, scope string) []int {
	s := sp.State
	n := len(s.Seats)
	switch scope {
	case "villain":
		if sp.Villain >= 0 {
			return []int{sp.Villain}
		}
		return nil
	case "behind":
		order := postflopOrder
		if s.Round == 0 {
			order = preflopOrder
		}
		var seats []int
		for i, x := range s.Seats {
			if i != s.Seat && !x.Folded && order(i, s.Button, n) > order(s.Seat, s.Button, n) {
				seats = append(seats, i)
			}
		}
		return seats
	}
	for i, x := range s.Seats {
		if i != s.Seat && !x.Folded && positionOf(i, s.Button, n) == strings.ToUpper(scope) {
			return []int{i}
		}
	}
	return nil
}

// parseScope reads a scope's label condition: villain: nit, behind:
// [nit, rock], bb: any. A label holds when every chair in the scope meets
// all its stats (and there is one); any when the scope has a chair; none
// when it has none.
func (p *parser) parseScope(k, v *yaml.Node, scope string) (Cond, bool) {
	c := Cond{Key: scope, Text: nodeText(v)}
	f, ok := p.parseItems(v, scope, func(n *yaml.Node, t string) (func(*Spot) bool, bool) {
		switch t {
		case "any":
			return func(sp *Spot) bool { return len(chairs(sp, scope)) > 0 }, true
		case "none":
			return func(sp *Spot) bool { return len(chairs(sp, scope)) == 0 }, true
		}
		l := p.labels[t]
		if l == nil {
			defined := "this file defines none"
			if len(p.labels) > 0 {
				defined = "this file defines " + strings.Join(sortedKeys(p.labels), ", ")
			}
			p.fail(n, "%s: %q is not a label%s; the labels: section defines them (%s), and any and none are words too", scope, t, suggest(t, sortedKeys(p.labels)), defined)
			return nil, false
		}
		return func(sp *Spot) bool {
			seats := chairs(sp, scope)
			for _, seat := range seats {
				for _, s := range l.Stats {
					if !s.holds(sp, seat) {
						return false
					}
				}
			}
			return len(seats) > 0
		}, true
	})
	c.match = f
	return c, ok
}

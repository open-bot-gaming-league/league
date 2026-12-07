package rules

import (
	"fmt"
	"math"
	"slices"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Decision is one decision and why: the spot's words, each rule that
// took part, the mix they made, and the move drawn from it.
type Decision struct {
	Hand   int
	Header string         // the spot, in the words rules read
	Parts  []Contribution // every rule that took part, in file order
	Floor  string         // when no base or override matched: the odds play and why
	Mix    []Leaf         // the final mix
	Chosen string         // the leaf drawn
	Action sdk.Action     // the move played
	Note   string         // how the leaf became a legal move, when it was not one as written
}

// Contribution is one rule's part in a decision.
type Contribution struct {
	Rule  *Rule
	Share float64 // of the merged play (base and override); 0 for a modifier
}

// Leaf is one action and size of a mix, with its chance.
type Leaf struct {
	Name   string // "call", "raise 3x"
	Chance float64
	row    Row
}

// String is the decision in lines: the spot, one per rule, the result.
func (d *Decision) String() string {
	var b strings.Builder
	b.WriteString(d.Header)
	for _, c := range d.Parts {
		r := c.Rule
		switch r.Kind {
		case Modifier:
			fmt.Fprintf(&b, "\n  modifier %-24q %s", r.Name, adjustText(r.Adjust))
		default:
			fmt.Fprintf(&b, "\n  %-8v %-24q w%s %3.0f%%  %s", r.Kind, r.Name, trim(r.Weight), c.Share*100, playText(r.Play))
		}
	}
	if d.Floor != "" {
		fmt.Fprintf(&b, "\n  floor    %s", d.Floor)
	}
	fmt.Fprintf(&b, "\n  => %s -> %v", mixText(d.Mix), d.Action)
	if d.Note != "" {
		fmt.Fprintf(&b, " (%s)", d.Note)
	}
	return b.String()
}

func trim(x float64) string {
	return strings.TrimSuffix(strings.TrimRight(fmt.Sprintf("%.2f", x), "0"), ".")
}

func playText(rows []Row) string {
	var parts []string
	for _, r := range rows {
		parts = append(parts, fmt.Sprintf("%s %.0f%%", r.Leaf(), r.Share*100))
	}
	return strings.Join(parts, ", ")
}

func adjustText(a map[string]float64) string {
	var parts []string
	for _, k := range sortedKeys(a) {
		parts = append(parts, k+" x"+trim(a[k]))
	}
	return strings.Join(parts, ", ")
}

func mixText(m []Leaf) string {
	var parts []string
	for _, l := range m {
		parts = append(parts, fmt.Sprintf("%s %.0f%%", l.Name, l.Chance*100))
	}
	return strings.Join(parts, ", ")
}

// Decide works out the mix for a spot and draws a move from it with the
// state's Rand.
//
//  1. Every rule whose conditions all hold takes part.
//  2. Overrides, if any matched, merge by weight and are the mix; nothing
//     else applies.
//  3. Otherwise the bases merge by weight (a weighted average of their
//     rows), then each modifier multiplies its actions (and raise sizes),
//     and the mix is scaled back to 100%.
//  4. With no base, the floor plays the odds: facing a bet, call when the
//     equity against a random hand is at least the price, else fold;
//     otherwise check. Modifiers apply to the floor too.
func (b *Book) Decide(sp *Spot) *Decision {
	d := &Decision{Hand: sp.State.Hand}
	var bases, overrides, mods []*Rule
	for _, r := range b.Rules {
		if !r.matches(sp) {
			continue
		}
		switch r.Kind {
		case Base:
			bases = append(bases, r)
		case Override:
			overrides = append(overrides, r)
		case Modifier:
			mods = append(mods, r)
		}
	}
	sizeFactor := 1.0
	var mix []Leaf
	switch {
	case len(overrides) > 0:
		mix = d.merge(overrides)
	default:
		if len(bases) > 0 {
			mix = d.merge(bases)
		} else {
			mix = d.floor(sp)
		}
		for _, m := range mods {
			d.Parts = append(d.Parts, Contribution{Rule: m})
			for i := range mix {
				if f, ok := m.Adjust[mix[i].row.Action]; ok {
					mix[i].Chance *= f
				}
			}
			if f, ok := m.Adjust["size"]; ok {
				sizeFactor *= f
			}
		}
		if total(mix) == 0 {
			// Every action was multiplied away: the floor plays.
			mix = d.floor(sp)
		}
	}
	slices.SortStableFunc(d.Parts, func(a, b Contribution) int { return a.Rule.Line - b.Rule.Line })
	t := total(mix)
	for i := range mix {
		mix[i].Chance /= t
	}
	d.Mix = mix
	d.Header = header(sp) // last: it shows the equity if a rule or the floor read it
	leaf := draw(mix, sp.State.Rand)
	d.Chosen = leaf.Name
	d.Action, d.Note = resolve(sp, leaf.row, sizeFactor)
	if sizeFactor != 1 && leaf.row.Action == "raise" {
		d.Note = strings.TrimPrefix(d.Note+"; size x"+trim(sizeFactor), "; ")
	}
	return d
}

func (r *Rule) matches(sp *Spot) bool {
	for _, c := range r.When {
		if !c.match(sp) {
			return false
		}
	}
	return true
}

// merge is the weighted average of rules' plays, recording each rule's
// share.
func (d *Decision) merge(rules []*Rule) []Leaf {
	w := 0.0
	for _, r := range rules {
		w += r.Weight
	}
	var mix []Leaf
	for _, r := range rules {
		share := r.Weight / w
		d.Parts = append(d.Parts, Contribution{Rule: r, Share: share})
		for _, row := range r.Play {
			mix = add(mix, row, share*row.Share)
		}
	}
	return mix
}

func add(mix []Leaf, row Row, chance float64) []Leaf {
	for i := range mix {
		if mix[i].Name == row.Leaf() {
			mix[i].Chance += chance
			return mix
		}
	}
	return append(mix, Leaf{Name: row.Leaf(), Chance: chance, row: row})
}

func total(mix []Leaf) float64 {
	t := 0.0
	for _, l := range mix {
		t += l.Chance
	}
	return t
}

// floor is the odds play.
func (d *Decision) floor(sp *Spot) []Leaf {
	if sp.State.Legal.Call == 0 {
		d.Floor = "no rule: nothing to call, check"
		return []Leaf{{Name: "check", Chance: 1, row: Row{Action: "check"}}}
	}
	eq := sp.Equity()
	if eq >= sp.Price {
		d.Floor = fmt.Sprintf("no rule: equity %.2f >= price %.2f, call", eq, sp.Price)
		return []Leaf{{Name: "call", Chance: 1, row: Row{Action: "call"}}}
	}
	d.Floor = fmt.Sprintf("no rule: equity %.2f < price %.2f, fold", eq, sp.Price)
	return []Leaf{{Name: "fold", Chance: 1, row: Row{Action: "fold"}}}
}

// rng is what draw needs of State.Rand.
type rng interface{ Float64() float64 }

func draw(mix []Leaf, r rng) Leaf {
	x := r.Float64()
	for _, l := range mix {
		if x < l.Chance {
			return l
		}
		x -= l.Chance
	}
	for i := len(mix) - 1; i >= 0; i-- {
		if mix[i].Chance > 0 {
			return mix[i]
		}
	}
	return mix[len(mix)-1]
}

// resolve turns a row into a legal move, saying how when it had to
// change it.
func resolve(sp *Spot, row Row, sizeFactor float64) (sdk.Action, string) {
	s := sp.State
	l := s.Legal
	switch row.Action {
	case "fold":
		if l.Check {
			return sdk.Action{Kind: sdk.Check}, "fold with a free check: check"
		}
		return sdk.Action{Kind: sdk.Fold}, ""
	case "check":
		if !l.Check {
			return sdk.Action{Kind: sdk.Fold}, "check facing a bet: fold"
		}
		return sdk.Action{Kind: sdk.Check}, ""
	case "call":
		if l.Call == 0 {
			return s.CheckOrCall(), "call with nothing to call: check"
		}
		return sdk.Action{Kind: sdk.Call}, ""
	case "allin":
		return s.AllIn(), ""
	}
	if !l.CanRaise() {
		return s.CheckOrCall(), "no raise possible: " + s.CheckOrCall().String()
	}
	to := raiseTo(sp, row.Size)
	if sizeFactor != 1 {
		base := s.InRound + l.Call
		to = base + int(math.Round(float64(to-base)*sizeFactor))
	}
	a := s.RaiseTo(to)
	note := ""
	switch {
	case to < l.MinTo:
		note = fmt.Sprintf("%d is below the smallest raise: %d", to, a.To)
	case to > l.MaxTo:
		note = fmt.Sprintf("%d is more than the stack: all-in %d", to, a.To)
	}
	return a, note
}

// raiseTo is the chips a size puts the seat at in this round.
func raiseTo(sp *Spot, z Size) int {
	s := sp.State
	bb := float64(s.BigBlind)
	faced := 0 // the most any seat has in this round: what the raise is over
	for _, x := range s.Seats {
		faced = max(faced, x.InRound)
	}
	var to float64
	switch {
	case z.Min:
		return s.Legal.MinTo
	case z.BB > 0:
		to = z.BB * bb
	case z.X > 0:
		to = z.X * float64(faced)
	case z.Pot > 0:
		to = float64(s.InRound+s.Legal.Call) + z.Pot*float64(s.Pot+s.Legal.Call)
	}
	to += z.PerLimper * bb * float64(sp.Limpers)
	to += z.PerCaller * bb * float64(sp.Callers)
	to += z.PerCallerX * float64(faced) * float64(sp.Callers)
	to += z.PlusBB * bb
	return int(math.Round(to))
}

// header is the spot in one line: hand number, street, position, the
// action faced, the hand's words, the numbers.
func header(sp *Spot) string {
	s := sp.State
	var b strings.Builder
	fmt.Fprintf(&b, "#%d %s %s", s.Hand, sp.Street, sp.Position)
	if sp.InPosition {
		b.WriteString(" (in position)")
	}
	fmt.Fprintf(&b, " %s%s", cards(s.Hole[:]), boardText(s.Board))
	acts := sortedKeys(sp.Action)
	fmt.Fprintf(&b, " | %s", strings.Join(acts, " "))
	if sp.Limpers > 0 {
		fmt.Fprintf(&b, ", %d limper(s)", sp.Limpers)
	}
	if sp.Callers > 0 {
		fmt.Fprintf(&b, ", %d caller(s)", sp.Callers)
	}
	if !math.IsNaN(sp.Bet) && s.Round > 0 {
		fmt.Fprintf(&b, ", bet %.0f%% pot", sp.Bet*100)
	}
	if sp.Villain >= 0 {
		fmt.Fprintf(&b, ", villain %s", positionOf(sp.Villain, s.Button, len(s.Seats)))
	}
	if s.Round == 0 {
		fmt.Fprintf(&b, " | %s top %.0f%%", sp.Starting, sp.Starting.Top()*100)
	} else {
		fmt.Fprintf(&b, " | %s", strings.Join(handText(sp.Hand), ", "))
		if sp.Hand.Outs > 0 {
			fmt.Fprintf(&b, " (%d outs)", sp.Hand.Outs)
		}
		fmt.Fprintf(&b, " | %s", strings.Join(boardWords(sp.Board), " "))
	}
	fmt.Fprintf(&b, " | pot %sbb spr %.1f", trim(sp.Pot), sp.SPR)
	if s.Legal.Call > 0 {
		fmt.Fprintf(&b, " price %.2f", sp.Price)
	}
	if !math.IsNaN(sp.equity) {
		fmt.Fprintf(&b, " eq %.2f", sp.equity)
	}
	return b.String()
}

func cards(cs []sdk.Card) string {
	var parts []string
	for _, c := range cs {
		parts = append(parts, c.String())
	}
	return strings.Join(parts, "")
}

func boardText(cs []sdk.Card) string {
	if len(cs) == 0 {
		return ""
	}
	return " on " + cards(cs)
}

// handText is the hand's words, made class first.
func handText(h Hand) []string {
	w := []string{h.Made.String()}
	if h.Made == TopPair {
		w[0] += " " + h.Kicker.String() + " kicker"
	}
	for _, k := range []string{"combo_draw", "nut_flush_draw", "flush_draw", "oesd", "gutshot", "backdoor_flush", "backdoor_straight", "overcards", "overcard", "air", "nut_flush_blocker", "flush_blocker", "top_pair_blocker"} {
		if postflopWords[k](h) {
			w = append(w, k)
		}
	}
	return w
}

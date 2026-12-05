package nn

import (
	"math"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The action menu, 13 entries: fold; check or call; four preflop opens in
// big blinds (plus one big blind per limper), offered only before anyone
// has raised preflop; six raises as fractions of the pot after the call,
// offered everywhere else; all-in.
const NActions = 13

const (
	aFold  = 0
	aCall  = 1
	aOpen0 = 2
	aFrac0 = 6
	aAllIn = 12
)

var openBB = [...]float64{2, 2.5, 3, 4}

// raiseFrac: the raise adds this fraction of the pot after the call.
var raiseFrac = [...]float64{0.33, 0.5, 0.75, 1.0, 1.5, 2.5}

// Mask is a legal set over the menu, one bit per entry.
type Mask uint16

// Has reports entry i legal.
func (m Mask) Has(i int) bool { return m&(1<<i) != 0 }

// unopened reports a preflop decision before any raise, and the limpers.
func (t *table) unopened() (bool, int) {
	if t.s.Round != sdk.Preflop {
		return false, 0
	}
	limpers := 0
	for _, m := range t.moves {
		if m.round != sdk.Preflop {
			continue
		}
		switch m.kind {
		case kRaise, kAllIn:
			return false, 0
		case kCall:
			limpers++
		}
	}
	return true, limpers
}

// target is the raise-to total of an open or fraction entry, before it is
// moved into the legal range.
func (t *table) target(a int) int {
	if a >= aOpen0 && a < aFrac0 {
		_, limpers := t.unopened()
		return int(math.Round((openBB[a-aOpen0] + float64(limpers)) * float64(t.s.BigBlind)))
	}
	call := t.s.Legal.Call
	return t.s.InRound + call + int(raiseFrac[a-aFrac0]*float64(t.s.Pot+call))
}

// mask is the menu's legal set. A raise entry is legal when its total,
// raised to the minimum, is below all-in (the all-in entry covers the
// rest) and differs from the entry before it.
func (t *table) mask() Mask {
	l := t.s.Legal
	var m Mask
	if !l.Check {
		m |= 1 << aFold
	}
	if l.Check || l.Call > 0 {
		m |= 1 << aCall
	}
	if t.fullRaise() {
		lo, hi := aFrac0, aAllIn
		if open, _ := t.unopened(); open {
			lo, hi = aOpen0, aFrac0
		}
		prev := -1
		for a := lo; a < hi; a++ {
			to := max(t.target(a), l.MinTo)
			if to < l.MaxTo && to != prev {
				m |= 1 << a
				prev = to
			}
		}
	}
	if l.CanRaise() {
		m |= 1 << aAllIn
	}
	return m
}

// action is entry a as a move.
func (t *table) action(a int) sdk.Action {
	l := t.s.Legal
	switch a {
	case aFold:
		return sdk.Action{Kind: sdk.Fold}
	case aCall:
		if l.Check {
			return sdk.Action{Kind: sdk.Check}
		}
		return sdk.Action{Kind: sdk.Call}
	case aAllIn:
		return sdk.Action{Kind: sdk.Raise, To: l.MaxTo}
	}
	return sdk.Action{Kind: sdk.Raise, To: max(t.target(a), l.MinTo)}
}

// pick draws an entry from softmax(logits) over the legal ones.
func pick(logits *[NActions]float32, mask Mask, u float64) int {
	m := math.Inf(-1)
	for i := range NActions {
		if mask.Has(i) {
			m = math.Max(m, float64(logits[i]))
		}
	}
	var pr [NActions]float64
	sum := 0.0
	best, bestP := aCall, -1.0
	for i := range NActions {
		if mask.Has(i) {
			pr[i] = math.Exp(float64(logits[i]) - m)
			sum += pr[i]
			if pr[i] > bestP {
				best, bestP = i, pr[i]
			}
		}
	}
	if sum == 0 {
		return aCall
	}
	u *= sum
	last := best
	for i := range NActions {
		if !mask.Has(i) {
			continue
		}
		last = i
		if u < pr[i] {
			return i
		}
		u -= pr[i]
	}
	return last
}

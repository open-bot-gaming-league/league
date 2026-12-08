// Command perch is Perch, a beginner bot: plain code, no rule engine. It
// plays a tight, aggressive game by the numbers, eleven rules in all, and
// each rule is one commented block in Decide below, read top to bottom:
// the first rule that fits the spot makes the move. Under the rules sits a
// short classifier, which reads from the State only what those rules ask
// about: the street, what the players before Perch did, Perch's position,
// how strong its hand is, and the price of a call.
//
// Perch is meant to be read and copied, not to win: it gives up chips to
// stay simple. It is written for the league's six-seat tables. Its hand
// bands and sizes are six-seat ones; at a smaller table it plays the same
// rules, untuned, and it is not meant for heads-up.
//
//	GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o perch.wasm ./sdk/bots/perch
//
// Run it from poker/engine, the Go module's root.
package main

import (
	"math"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Perch is the bot. It keeps nothing between moves: every decision is
// made from the State alone.
type Perch struct{}

func (Perch) Act(s sdk.State) sdk.Action { return Decide(s) }

// Decide is Perch's move: the eleven rules, in order.
func Decide(s sdk.State) sdk.Action {
	x := classify(s)

	if x.preflop {
		// Rule 1: open the top 18%. Nobody has bet yet (everyone before
		// Perch folded): with a hand in the top 18% of starting hands,
		// raise to 2.5 big blinds, the usual size for a first raise. The
		// rest are folded by rule 9: coming in with a weak hand, with
		// players still to act behind, loses more than it wins. (An all-in
		// for less than a raise, called or not, counts as no bet here.)
		if x.action == unopened && x.top <= 0.18 {
			return s.RaiseTo(int(math.Round(2.5 * float64(s.BigBlind))))
		}

		// Rule 2: raise limpers with the top 18%. One or more players
		// just called the big blind (limped) and nobody raised. Limpers
		// usually hold middling hands, so the same good hands that open
		// raise them: to 3 big blinds, plus 1 more for each limper, so
		// each of them has to pay more to see the flop.
		if x.action == limped && x.top <= 0.18 {
			return s.RaiseTo((3 + x.limpers) * s.BigBlind)
		}

		// Rule 3: 3-bet the top 5% in position. One player has raised
		// (an open) and Perch will act after the raiser on every later
		// street. With the very best hands, raise again (a 3-bet) to 3
		// times the raise: the strong hand wants more chips in the pot,
		// and acting last makes the rest of the hand easier to play.
		if x.action == open && x.inPosition && x.top <= 0.05 {
			return s.RaiseTo(3 * x.faced)
		}

		// Rule 4: 3-bet the top 5% out of position. The same hands as
		// rule 3, but Perch will act before the raiser after the flop.
		// Raise a little more, 3.5 times: acting first is a handicap, so
		// Perch charges more now to make the raiser fold more often, or
		// to have the bigger hand when they don't.
		if x.action == open && !x.inPosition && x.top <= 0.05 {
			return s.RaiseTo(int(math.Round(3.5 * float64(x.faced))))
		}

		// Rule 5: call an open with the next 7%. Facing one raise, the
		// hands just below the 3-bet hands (inside the top 12%) are good
		// enough to see a flop but not to raise with: call.
		if x.action == open && x.top <= 0.12 {
			return s.CheckOrCall()
		}

		// Rule 6: the big blind defends wider. In the big blind, Perch
		// already has a big blind in the pot, so a call costs less than
		// it does from any other seat, and the price is better. Call a
		// raise with anything in the top 25%. (Usually the big blind
		// acts last and the call ends the betting, but not always: a
		// player who limped before the raise can still raise again.)
		if x.action == open && x.bigBlind && x.top <= 0.25 {
			return s.CheckOrCall()
		}

		// Rule 7: all-in with the top 3%. Facing a 3-bet or more (the
		// raises keep coming), only the very top hands are worth going
		// on with as a raise: put every chip in. That can be up to
		// 400 big blinds at a deep table, so this rule makes the biggest
		// swings Perch has.
		if x.action == threeBetPlus && x.top <= 0.03 {
			return s.AllIn()
		}

		// Rule 8: call a 3-bet or more with the next 3%. The hands just
		// below the all-in hands (inside the top 6%) call, and see the
		// flop.
		if x.action == threeBetPlus && x.top <= 0.06 {
			return s.CheckOrCall()
		}

		// Rule 9: fold the rest. Every other hand before the flop is
		// folded, or checked when checking is free (the big blind when
		// everyone just called).
		return s.CheckOrFold()
	}

	// Rule 10: bet or raise a strong hand. After the flop, Perch reads
	// its hand as its chance to win against one random hand (the
	// classifier works it out). Above 65% the hand is strong: bet, or
	// raise a bet, by two-thirds of the pot, to be paid by worse hands.
	// (When a raise isn't possible, because someone is all-in, this
	// calls.)
	if x.equity > 0.65 {
		return s.RaisePot(2.0 / 3)
	}

	// Rule 11: bet the flop once after raising before it. Perch made
	// the last raise before the flop, and nobody has bet on the flop
	// yet: bet half the pot whatever it holds (a continuation bet). The
	// others often missed the flop and fold, and the raise before the
	// flop has said Perch is strong.
	if s.Round == sdk.Flop && x.raisedLastPreflop && !x.betThisStreet {
		return s.RaisePot(0.5)
	}

	// No rule fits: play the odds. With nothing to call, check. Facing a
	// bet, call when the chance to win is at least the price of the
	// call (the share of the pot, after calling, that the call is), and
	// fold when it is less.
	if s.Legal.Call == 0 {
		return s.CheckOrCall()
	}
	if x.equity >= x.price {
		return s.CheckOrCall()
	}
	return s.CheckOrFold()
}

// The betting Perch faces before the flop.
const (
	unopened     = iota // no limp and no full raise (rule 1 says why a short all-in counts as none)
	limped              // one or more calls of the big blind, no raise
	open                // one raise (callers after it included)
	threeBetPlus        // two raises or more: a 3-bet, 4-bet, ...
)

// situation is what the rules read of a spot.
type situation struct {
	preflop    bool
	action     int     // unopened, limped, open or threeBetPlus: before the flop
	limpers    int     // calls of the big blind before any raise
	faced      int     // the chips a call matches: what a 3-bet is 3 times
	inPosition bool    // Perch acts after the raiser on the streets after the flop
	bigBlind   bool    // Perch is the big blind
	top        float64 // the hand's band: 0.03 for the top 3%, ... 0.25, or 1 for the rest

	raisedLastPreflop bool    // Perch made the last raise before the flop
	betThisStreet     bool    // someone has bet in this round, even all-in for less than a raise
	equity            float64 // after the flop: the chance to win against one random hand
	price             float64 // a call's share of the pot after calling
}

// classify reads the spot with the SDK's state helpers. A raise is a full
// raise: an all-in for less than a full raise doesn't count (see the
// helpers in the sdk package), so after an open and a short shove Perch
// still faces one raise, and rule 5 or 8 calls the little that is left,
// or rule 9 folds.
func classify(s sdk.State) situation {
	x := situation{
		preflop:           s.Round == sdk.Preflop,
		limpers:           s.Limpers(),
		faced:             s.InRound + s.Legal.Call,
		inPosition:        s.InPosition(),
		bigBlind:          s.IsBigBlind(),
		top:               topOf(s.Hole),
		raisedLastPreflop: s.LastRaiser(sdk.Preflop) == s.Seat,
		betThisStreet:     s.Facing(), // any bet or raise, an all-in for less included
		price:             s.Price(),
	}
	switch raises := s.FullRaises(); {
	case raises >= 2:
		x.action = threeBetPlus
	case raises == 1:
		x.action = open
	case x.limpers > 0:
		x.action = limped
	}
	if !x.preflop {
		x.equity = s.Equity(300) // 300 random deals: a few hundred is plenty for a decision
	}
	return x
}

// The starting hands Perch plays, best first, in bands by how much of all
// starting hands each band and the bands above it cover. A hand is ranked
// by its chance to win against one random hand with the whole board to
// come, so pairs rank high: the top 3% is 99 and better. Two ranks, high
// first, then "s" for the same suit or "o" for two suits; a pair is just
// its ranks. Every hand not listed is in no band.
var bands = []struct {
	top   float64
	hands string
}{
	{0.03, "AA KK QQ JJ TT 99"},
	{0.05, "88 AKs AQs 77 AJs"},
	{0.06, "AKo ATs"},
	{0.12, "AQo AJo KQs 66 A9s ATo KJs A8s KTs KQo A7s"},
	{0.18, "A9o KJo 55 QJs K9s A5s A8o A6s KTo QTs A4s"},
	{0.25, "A7o K8s A3s QJo K9o A6o A5o Q9s JTs K7s A2s QTo"},
}

// topOf is the band of two hole cards: 0.03 for the top 3%, and so on;
// 1 for a hand in no band.
func topOf(hole [2]sdk.Card) float64 {
	const ranks = "23456789TJQKA"
	hi, lo := hole[0].Rank(), hole[1].Rank()
	if hi < lo {
		hi, lo = lo, hi
	}
	name := string(ranks[hi]) + string(ranks[lo])
	switch {
	case hi == lo: // a pair
	case hole[0].Suit() == hole[1].Suit():
		name += "s"
	default:
		name += "o"
	}
	for _, b := range bands {
		for _, h := range strings.Fields(b.hands) {
			if h == name {
				return b.top
			}
		}
	}
	return 1
}

// main is here because a wasm bot is a main package (wasm.go registers
// Perch); go test ./sdk/bots/perch checks each rule's spot.
func main() {}

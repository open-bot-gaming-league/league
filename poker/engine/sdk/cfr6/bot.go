package cfr6

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Bot plays a blueprint: an sdk.Bot.
type Bot struct {
	BP *Blueprint
	// Decisions and Fallbacks count decisions, and those the blueprint
	// had no strategy for (played by Fallback).
	Decisions, Fallbacks int
}

// NewBot plays bp.
func NewBot(bp *Blueprint) *Bot { return &Bot{BP: bp} }

// Act plays one decision.
func (b *Bot) Act(s sdk.State) sdk.Action {
	b.Decisions++
	in := Abstract(&s, nil)
	allowed := in.Allowed(&s)
	p, ok := b.BP.Probs(in.Key())
	if ok {
		total := 0
		for a := range p {
			if !allowed[a] {
				p[a] = 0
			}
			total += int(p[a])
		}
		if total > 0 {
			u := s.Rand.IntN(total)
			for a := range p {
				if u < int(p[a]) {
					return Move(&s, &in, a)
				}
				u -= int(p[a])
			}
		}
	}
	b.Fallbacks++
	return Move(&s, &in, Fallback(&s, &in))
}

// Fallback is the abstract action for a state the blueprint never trained:
// an unraised pot that reaches the big blind after limps, a sequence the
// trainer never sampled. It is deliberately plain: raise strong hands,
// continue when the price is right, check when free, else fold. Like the
// strategy, it never limps.
func Fallback(s *sdk.State, in *Info) int {
	allowed := in.Allowed(s)
	price := 0.0
	if s.Legal.Call > 0 {
		price = float64(s.Legal.Call) / float64(s.Pot+s.Legal.Call)
	}
	var strength float64
	if s.Round == sdk.Preflop {
		strength = preflopStrength(s.Hole)
	} else {
		strength = HS(s.Hole, s.Board)
	}
	switch {
	case strength >= .85 && allowed[R]:
		return R
	case allowed[C] && (s.Legal.Call == 0 || strength >= price+.1):
		return C
	case allowed[F]:
		return F
	case allowed[R]:
		return R
	}
	return C
}

// preflopStrength puts a starting hand on HS's scale, roughly: pairs and
// high cards rank by rank sum, suited a little higher. The hands at or
// above .85, where Fallback raises, are TT+, AK, AQ, AJs and KQs.
func preflopStrength(h [2]sdk.Card) float64 {
	a, b := h[0].Rank(), h[1].Rank()
	if a < b {
		a, b = b, a
	}
	if a == b {
		return .55 + .04*float64(a) // 22 .55 .. TT .87 .. AA 1.03
	}
	v := .3 + .025*float64(a+b) // AK .875, AQ .85, 72 .425
	if h[0].Suit() == h[1].Suit() {
		v += .03
	}
	return v
}

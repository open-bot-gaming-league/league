package cfr6

import (
	"math"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The one bet size of each abstract raise, in chips. A raise that would
// leave less than allInBelow of the stack behind is made all-in instead,
// and so is the last raise a cap allows (preflop's 4th, heads-up
// postflop's 3rd).
const allInBelow = 0.4

// Move is the legal sdk.Action that abstract action a stands for in s.
// Info is s's abstract view (Abstract(s, ...)).
func Move(s *sdk.State, in *Info, a int) sdk.Action {
	switch a {
	case F:
		return s.CheckOrFold()
	case C:
		return s.CheckOrCall()
	}
	if !s.Legal.CanRaise() || in.Raises >= in.Cap {
		return s.CheckOrCall()
	}
	return s.RaiseTo(raiseTo(s, in))
}

// raiseTo is the size rule: the round total the seat raises to.
func raiseTo(s *sdk.State, in *Info) int {
	bet := 0 // the most any seat has in this round: what a call matches
	for _, x := range s.Seats {
		bet = max(bet, x.InRound)
	}
	var to int
	switch {
	case in.Raises+1 == in.Cap && in.Cap != MultiwayCap:
		return s.Legal.MaxTo // the cap's last raise is all-in
	case s.Round == sdk.Preflop && in.Raises == 0:
		to = s.BigBlind * 5 / 2
		if sb := (s.Button + 1) % len(s.Seats); len(s.Seats) > 2 && s.Seat == sb {
			to = 3 * s.BigBlind
		}
		if in.Limpers > 0 { // over limpers: 3 big blinds plus one per limper
			to = (3 + in.Limpers) * s.BigBlind
		}
	case s.Round != sdk.Preflop && bet == 0:
		to = int(math.Round(2.0 / 3.0 * float64(s.Pot)))
	default:
		to = 3 * bet
	}
	if behind := s.Stack - (to - s.InRound); float64(behind) < allInBelow*float64(s.Stack) {
		return s.Legal.MaxTo
	}
	return to
}

package session

import "github.com/open-bot-gaming-league/league/poker/engine/sdk"

// Sample players for tests and the table command. They are not house bots.

// Caller checks when it can and calls otherwise.
type Caller struct{}

func (Caller) Act(s sdk.State) sdk.Action { return s.CheckOrCall() }

// Random picks among its legal moves with its seat's Rand: fold a quarter
// of the time it faces a bet, raise a fifth of the time it can (all-in one
// raise in ten), else check or call.
type Random struct{}

func (Random) Act(s sdk.State) sdk.Action {
	l, r := s.Legal, s.Rand
	switch {
	case l.Fold && r.IntN(4) == 0:
		return sdk.Action{Kind: sdk.Fold}
	case l.CanRaise() && r.IntN(5) == 0:
		to := l.MinTo + r.IntN(min(l.MaxTo-l.MinTo, 4*BigBlind)+1)
		if r.IntN(10) == 0 {
			to = l.MaxTo
		}
		return sdk.Action{Kind: sdk.Raise, To: to}
	}
	return s.CheckOrCall()
}

package sdk

// Helpers that read the betting so far from State.History, for bots that
// play by the situation: how many raises, who made the last one, how many
// limped, position, the price of a call.
//
// Only a full raise counts as a raise: one that raises by at least as much
// as the last bet or raise did (the big blind, for the first one in a
// round). An all-in for less is not counted, so a 300-chip shove over a
// raise to 250 doesn't read as a re-raise: the player facing it still
// faces one raise, with 50 more to call.
//
// This count is not whether betting is open to you. A seat that has acted
// may raise again once the wagers since it last acted add up to a full
// raise, so several short all-ins together can reopen it: over an open to
// 250, shoves to 300 and then 410 count as no raise here, yet they put the
// opener 160 behind, more than a full raise (150), and the opener may
// raise. Whether you may raise now is s.Legal.CanRaise().

// FullRaises is how many full raises have been made in this round,
// counting the seat's own. A bet after the flop is the first.
func (s State) FullRaises() int {
	n, _, _ := s.betting(s.Round)
	return n
}

// LastRaiser is the chair that made the last full raise in round r, this
// seat's own included; -1 if no one has.
func (s State) LastRaiser(r Round) int {
	_, last, _ := s.betting(r)
	return last
}

// Limpers is how many players called the big blind before anyone raised
// (before the flop; the count stays the same after it). A call of an
// all-in above the big blind is not a limp, even one short of a raise.
func (s State) Limpers() int {
	_, _, limpers := s.betting(Preflop)
	return limpers
}

// InPosition reports whether this seat acts after the last full raiser of
// this round on the streets after the flop: it will see what they do
// before it has to act. False when no one has raised, or when this seat
// made the last raise.
func (s State) InPosition() bool {
	last := s.LastRaiser(s.Round)
	return last >= 0 && last != s.Seat && s.postflopOrder(s.Seat) > s.postflopOrder(last)
}

// IsBigBlind reports whether this seat is the big blind: two seats after
// the button, or heads-up the seat that isn't the button.
func (s State) IsBigBlind() bool {
	n := len(s.Seats)
	if n == 2 {
		return s.Seat != s.Button
	}
	return s.Seat == (s.Button+2)%n
}

// Price is a call's share of the pot once called: call / (pot + call).
// A hand that wins at least that often gains by calling. 0 with nothing
// to call.
func (s State) Price() float64 {
	c := s.Legal.Call
	if c == 0 {
		return 0
	}
	return float64(c) / float64(s.Pot+c)
}

// postflopOrder is where a chair speaks after the flop: 0 first (the small
// blind) to n-1 last (the button); heads-up, the button speaks last.
func (s State) postflopOrder(chair int) int {
	n := len(s.Seats)
	if n == 2 {
		return 1 - (chair-s.Button+n)%n
	}
	return (chair - s.Button - 1 + n) % n
}

// betting walks round r's moves: the full raises, the last full raiser,
// and the calls made before any raise, full or not.
func (s State) betting(r Round) (raises, last, calls int) {
	last, raised := -1, false
	high, step := 0, s.BigBlind // the bet to match, and the last full raise's size
	if r == Preflop {
		high = s.BigBlind
	}
	for _, e := range s.History {
		if e.Round != r {
			continue
		}
		switch e.Kind {
		case Raise:
			raised = true
			if e.To-high >= step {
				raises, last, step = raises+1, e.Seat, e.To-high
			}
			high = max(high, e.To)
		case Call:
			if !raised {
				calls++
			}
		}
	}
	return raises, last, calls
}

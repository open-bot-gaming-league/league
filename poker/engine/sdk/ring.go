package sdk

import (
	"fmt"
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// RingState is what seat sees of a ring hand when it is to act: the State a
// bot gets at a table of 2 to 9 seats. hand numbers the table's hands from 1.
func RingState(h *engine.RingHand, hand, seat, bigBlind int, r *rand.Rand) State {
	l := h.Legal()
	s := State{
		Hand: hand, Seat: seat, Button: h.Button, Round: Round(h.Round()),
		Hole:     h.Seats[seat].Hole,
		Board:    append([]Card(nil), h.Board()...),
		Stack:    h.Seats[seat].Stack,
		InRound:  h.Seats[seat].InRound,
		Seats:    make([]SeatState, len(h.Seats)),
		Legal:    Legal{Fold: l.Fold, Check: l.Check, Call: l.Call},
		History:  make([]Event, len(h.Log)),
		BigBlind: bigBlind, Rand: r,
	}
	for i, x := range h.Seats {
		s.Seats[i] = SeatState{Stack: x.Stack, InRound: x.InRound, Folded: x.Folded}
		s.Pot += x.Put
	}
	if len(s.Seats) == 2 {
		s.OppStack, s.OppInRound = s.Seats[1-seat].Stack, s.Seats[1-seat].InRound
	}
	if l.Wager {
		s.Legal.MinTo, s.Legal.MaxTo = l.MinTo, l.MaxTo
	}
	for i, a := range h.Log {
		s.History[i] = Event{Seat: a.Seat, Round: Round(a.Round), Kind: kindOf(a.Kind), To: a.To, Cost: a.Cost}
	}
	return s
}

// PlayRing plays a, the move of the seat to act, in h.
func PlayRing(h *engine.RingHand, a Action) error {
	kind, err := engineKind(a.Kind)
	if err != nil {
		return err
	}
	if err := h.Play(kind, a.To); err != nil {
		return fmt.Errorf("%v: %w", a, err)
	}
	return nil
}

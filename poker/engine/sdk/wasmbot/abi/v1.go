package abi

import (
	"encoding/binary"
	"fmt"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The heads-up layout, VersionHeadsUp: what a heads-up host sends a module
// of that version.

const headV1 = 24 // words before the history

// EncodeStateV1 is EncodeState for a VersionHeadsUp guest: the heads-up
// layout, without Button and Seats.
func EncodeStateV1(b []byte, s sdk.State, randGen uint32) (int, error) {
	n := 4 * (headV1 + 5*len(s.History))
	if n > len(b) {
		return 0, fmt.Errorf("abi: a state of %d bytes does not fit %d", n, len(b))
	}
	if len(s.Board) > 5 {
		return 0, fmt.Errorf("abi: a board of %d cards", len(s.Board))
	}
	var board [5]int32
	for i, c := range s.Board {
		board[i] = int32(c)
	}
	w := make([]int32, 0, n/4)
	w = append(w, int32(s.Hand), int32(s.Seat), int32(s.Round), int32(s.Hole[0]), int32(s.Hole[1]), int32(len(s.Board)))
	w = append(w, board[:]...)
	w = append(w, int32(s.Pot), int32(s.Stack), int32(s.OppStack), int32(s.InRound), int32(s.OppInRound),
		bool32(s.Legal.Fold), bool32(s.Legal.Check), int32(s.Legal.Call), int32(s.Legal.MinTo), int32(s.Legal.MaxTo),
		int32(s.BigBlind), int32(len(s.History)), int32(randGen))
	for _, e := range s.History {
		w = append(w, int32(e.Seat), int32(e.Round), int32(e.Kind), int32(e.To), int32(e.Cost))
	}
	for i, x := range w {
		binary.LittleEndian.PutUint32(b[4*i:], uint32(x))
	}
	return n, nil
}

// DecodeStateV1 is EncodeStateV1's inverse; the State's Rand is left nil.
func DecodeStateV1(b []byte) (s sdk.State, randGen uint32, err error) {
	if len(b) < 4*headV1 {
		return s, 0, fmt.Errorf("abi: a short state (%d bytes)", len(b))
	}
	at := func(i int) int { return int(int32(binary.LittleEndian.Uint32(b[4*i:]))) }
	s.Hand, s.Seat, s.Round = at(0), at(1), sdk.Round(at(2))
	s.Hole = [2]sdk.Card{sdk.Card(at(3)), sdk.Card(at(4))}
	nb := at(5)
	if nb < 0 || nb > 5 {
		return s, 0, fmt.Errorf("abi: a board of %d cards", nb)
	}
	s.Board = make([]sdk.Card, nb)
	for i := range nb {
		s.Board[i] = sdk.Card(at(6 + i))
	}
	s.Pot, s.Stack, s.OppStack, s.InRound, s.OppInRound = at(11), at(12), at(13), at(14), at(15)
	s.Legal = sdk.Legal{Fold: at(16) != 0, Check: at(17) != 0, Call: at(18), MinTo: at(19), MaxTo: at(20)}
	s.BigBlind = at(21)
	nh, randGen := at(22), uint32(at(23))
	if nh < 0 || 4*(headV1+5*nh) > len(b) {
		return s, 0, fmt.Errorf("abi: a history of %d events in %d bytes", nh, len(b))
	}
	s.History = make([]sdk.Event, nh)
	for i := range nh {
		o := headV1 + 5*i
		s.History[i] = sdk.Event{Seat: at(o), Round: sdk.Round(at(o + 1)), Kind: sdk.Kind(at(o + 2)), To: at(o + 3), Cost: at(o + 4)}
	}
	return s, randGen, nil
}

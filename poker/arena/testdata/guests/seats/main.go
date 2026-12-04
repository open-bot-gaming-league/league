// Checks that the State's Button and Seats agree with the rest of it, on
// every decision, and replies with an error where they do not; else checks
// or calls. It runs heads-up (a default build) and at a ring (-tags
// obgl_ring).
package main

import (
	"fmt"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

func init() { wasmbot.Register(func() (sdk.Bot, error) { return bot{}, nil }) }

type bot struct{}

func (bot) Act(s sdk.State) sdk.Action {
	n := len(s.Seats)
	switch {
	case n < 2 || s.Seat >= n || s.Button < 0 || s.Button >= n:
		panic(fmt.Sprintf("seat %d, button %d of %d seats", s.Seat, s.Button, n))
	case s.Seats[s.Seat] != (sdk.SeatState{Stack: s.Stack, InRound: s.InRound}):
		panic(fmt.Sprintf("own seat %+v against stack %d, in round %d", s.Seats[s.Seat], s.Stack, s.InRound))
	case n == 2 && (s.Seats[1-s.Seat].Stack != s.OppStack || s.Seats[1-s.Seat].InRound != s.OppInRound):
		panic(fmt.Sprintf("other seat %+v against %d, %d", s.Seats[1-s.Seat], s.OppStack, s.OppInRound))
	}
	return s.CheckOrCall()
}

func main() {}

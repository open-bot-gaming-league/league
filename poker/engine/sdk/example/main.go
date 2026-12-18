// Command example is a six-seat bot to start from: myBot, below. In wasm it
// registers myBot (wasm.go); run natively, it prints how to build it, try
// it and submit it. From poker/engine, the Go module's root:
//
//	GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o mybot.wasm ./sdk/example
//
// then, from poker/arena, try it at a six-seat table against the beginner
// fish (cmd/try), and submit it with the bot command (sdk/cmd/bot).
package main

import (
	"fmt"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// myBot is yours to change. It plays pairs, aces and two big cards
// before the flop, and any pair after it.
type myBot struct{}

func (myBot) Act(s sdk.State) sdk.Action {
	if s.Round == sdk.Preflop {
		hi := max(s.Hole[0].Rank(), s.Hole[1].Rank())
		lo := min(s.Hole[0].Rank(), s.Hole[1].Rank())
		switch {
		case s.Made() == sdk.Pair || hi == sdk.Ace || lo >= sdk.Ten:
			if s.Facing() && s.InRound > s.BigBlind {
				return s.CheckOrCall() // we raised and were raised back: just call
			}
			return s.RaisePot(1) // a pot-sized raise
		default:
			return s.CheckOrFold()
		}
	}
	if s.Made() >= sdk.Pair {
		if s.Facing() {
			return s.CheckOrCall()
		}
		return s.RaisePot(0.5) // a half-pot bet
	}
	return s.CheckOrFold()
}

func main() {
	fmt.Print(`myBot is a six-seat bot. Build it as wasm, from poker/engine:

    GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o mybot.wasm ./sdk/example

try it against the beginner fish, from poker/arena:

    GOTOOLCHAIN=go1.27.3 go run ./cmd/try ../engine/mybot.wasm

and submit it, from poker/engine:

    go run ./sdk/cmd/bot submit -name mybot -version 1.0.0 -wasm mybot.wasm -division beginner
`)
}

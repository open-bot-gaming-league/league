// Burns about 60 million fuel on every decision: more than the arena's
// default 20 million a decision, less than a ring seat's 100 million.
package main

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

func init() { wasmbot.Register(func() (sdk.Bot, error) { return bot{}, nil }) }

var sink int

type bot struct{}

func (bot) Act(s sdk.State) sdk.Action {
	x := sink
	for i := range 3_000_000 {
		x = x*31 + i
	}
	sink = x
	return s.CheckOrCall()
}

func main() {}

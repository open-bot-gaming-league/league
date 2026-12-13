// Raises the pot with a pair or better (its hole cards and the board),
// and otherwise checks or calls: a quick, legal opponent for tests that
// bets, so a bot that folds and one that calls end a table with different
// chips. The arena's tests play a native copy (raiser, table_test.go).
package main

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

func init() { wasmbot.Register(func() (sdk.Bot, error) { return bot{}, nil }) }

type bot struct{}

func (bot) Act(s sdk.State) sdk.Action {
	if s.Made() >= sdk.Pair {
		return s.RaisePot(1)
	}
	return s.CheckOrCall()
}

func main() {}

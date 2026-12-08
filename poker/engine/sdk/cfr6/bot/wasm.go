//go:build wasip1

package main

import (
	"fmt"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

// In wasm, the bot plays the blueprint in its data directory.
func init() {
	wasmbot.Register(func() (sdk.Bot, error) {
		b, err := load("/data/cfr6.bp")
		if err != nil {
			return nil, err
		}
		return counted{b}, nil
	})
}

// counted writes the bot's decision and fallback counts to stderr every
// 1,000 decisions, so a session's report shows how often the blueprint
// had no answer.
type counted struct{ *cfr6.Bot }

func (c counted) Act(s sdk.State) sdk.Action {
	a := c.Bot.Act(s)
	if c.Decisions%1000 == 0 {
		fmt.Fprintf(os.Stderr, "cfr6 decisions %d fallbacks %d\n", c.Decisions, c.Fallbacks)
	}
	return a
}

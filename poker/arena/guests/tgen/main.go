// A rules-engine character as a wasm bot: one module, the character is
// its data. The data directory holds config.json (package rules, Config);
// animals/ has the league's four.
package main

import (
	"os"

	"github.com/open-bot-gaming-league/league/poker/arena/guests/tgen/rules"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

func init() {
	wasmbot.Register(func() (sdk.Bot, error) {
		data, err := os.ReadFile("/data/config.json")
		if err != nil {
			return nil, err
		}
		c, err := rules.ParseConfig(data)
		if err != nil {
			return nil, err
		}
		return rules.New(c)
	})
}

func main() {}

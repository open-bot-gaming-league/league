//go:build wasip1

package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots/stickleback"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

//go:embed genome.json
var genome []byte

func init() {
	wasmbot.Register(func() (sdk.Bot, error) {
		var g stickleback.Genome
		if len(genome) == 0 {
			return nil, fmt.Errorf("no selected genome")
		}
		if err := json.Unmarshal(genome, &g); err != nil {
			return nil, err
		}
		return stickleback.New(g), nil
	})
}

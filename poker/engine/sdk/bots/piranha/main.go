// Command piranha is a six-seat neural starter bot.
package main

import (
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	nn "github.com/open-bot-gaming-league/league/poker/engine/sdk/neural"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

const weightsSHA = "dd5f1965751b7c2106d689569630d997ea87ce2dd5d6f36588e114b63d2c4791"

func load(path string) (sdk.Bot, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	net, err := nn.Load(data, weightsSHA)
	if err != nil {
		return nil, err
	}
	return nn.New(net), nil
}

func init() {
	wasmbot.Register(func() (sdk.Bot, error) { return load("/data/piranha.bin") })
}

func main() {}

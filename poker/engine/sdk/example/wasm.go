//go:build wasip1

package main

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

// In wasm, the example is myBot (how to build it for the six-seat table: main.go).
func init() { wasmbot.Register(func() (sdk.Bot, error) { return myBot{}, nil }) }

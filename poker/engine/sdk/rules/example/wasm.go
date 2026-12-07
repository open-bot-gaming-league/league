//go:build wasip1

package main

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

// In wasm, the bot plays the embedded book.
func init() { wasmbot.Register(func() (sdk.Bot, error) { return load() }) }

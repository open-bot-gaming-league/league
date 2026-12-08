//go:build wasip1

package main

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

// In wasm, the bot is Perch, ready to submit:
//
//	GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o perch.wasm ./sdk/bots/perch
func init() { wasmbot.Register(func() (sdk.Bot, error) { return Perch{}, nil }) }

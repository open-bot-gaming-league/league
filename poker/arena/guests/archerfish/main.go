// Archerfish, a six-max bot that searches: Monte Carlo tree search from
// every decision to the showdown (package search).
package main

import (
	"github.com/open-bot-gaming-league/league/poker/arena/guests/archerfish/search"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

func init() {
	wasmbot.Register(func() (sdk.Bot, error) { return search.New(search.League()), nil })
}

func main() {}

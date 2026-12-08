// Command bot is cfr-6, the blueprint CFR bot, as a wasm bot. Its
// blueprint is its data file: the data directory holds cfr6.bp, written by
// cmd/cfr6train.
//
//	GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o cfr6.wasm ./sdk/cfr6/bot
//
// Natively, `go run ./sdk/cfr6/bot FILE` checks a blueprint file.
package main

import (
	"fmt"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6"
)

// load reads and checks the blueprint at path.
func load(path string) (*cfr6.Bot, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	bp, err := cfr6.ParseBlueprint(data)
	if err != nil {
		return nil, err
	}
	return cfr6.NewBot(bp), nil
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: bot BLUEPRINT")
		os.Exit(2)
	}
	b, err := load(os.Args[1])
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Printf("%s: %d infosets, %d iterations\n", os.Args[1], b.BP.Header.Infosets, b.BP.Header.Iterations)
}

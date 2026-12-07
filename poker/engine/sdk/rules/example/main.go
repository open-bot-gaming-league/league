// Command example is a rules bot: the rule file book.yaml, built into
// the bot. Edit book.yaml, check it, then build the bot to submit:
//
//	go run ./sdk/rules/example        # check book.yaml: every mistake, with its line
//	GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o rulesbot.wasm ./sdk/rules/example
//
// Run it from poker/engine, the Go module's root. The file is part of the
// module (go:embed), so the bot needs no data file.
package main

import (
	_ "embed"
	"fmt"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk/rules"
)

//go:embed book.yaml
var book []byte

// load parses the embedded book.
func load() (*rules.Bot, error) {
	b, err := rules.Parse("book.yaml", book)
	if err != nil {
		return nil, err
	}
	return rules.New(b), nil
}

func main() {
	bot, err := load()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Printf("book.yaml: %d rules\n", len(bot.Book.Rules))
}

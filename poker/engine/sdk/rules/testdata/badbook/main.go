// A rules bot whose rule file does not parse: it will not start, and
// says why. It plays at a ring (-tags obgl_ring) or heads-up.
package main

import (
	_ "embed"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/rules"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

//go:embed book.yaml
var book []byte

func init() {
	wasmbot.Register(func() (sdk.Bot, error) {
		b, err := rules.Parse("book.yaml", book)
		if err != nil {
			return nil, err
		}
		return rules.New(b), nil
	})
}

func main() {}

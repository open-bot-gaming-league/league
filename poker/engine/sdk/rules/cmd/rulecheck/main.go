// Command rulecheck reads rule files and reports every mistake in them,
// each with its line, or how many rules each holds.
//
//	go run github.com/open-bot-gaming-league/league/poker/engine/sdk/rules/cmd/rulecheck coach.yaml
package main

import (
	"fmt"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk/rules"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: rulecheck FILE.yaml...")
		os.Exit(2)
	}
	bad := false
	for _, path := range os.Args[1:] {
		src, err := os.ReadFile(path)
		if err == nil {
			var b *rules.Book
			if b, err = rules.Parse(path, src); err == nil {
				kinds := map[rules.Kind]int{}
				for _, r := range b.Rules {
					kinds[r.Kind]++
				}
				fmt.Printf("%s: %d rules (%d base, %d modifier, %d override), %d labels\n", path, len(b.Rules), kinds[rules.Base], kinds[rules.Modifier], kinds[rules.Override], len(b.Labels))
				continue
			}
		}
		fmt.Fprintln(os.Stderr, err)
		bad = true
	}
	if bad {
		os.Exit(1)
	}
}

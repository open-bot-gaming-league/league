package stickleback

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/rules"
	"testing"
)

func TestRanking(t *testing.T) {
	for i := 0; i < 52; i++ {
		for j := i + 1; j < 52; j++ {
			h := [2]sdk.Card{sdk.Card(i), sdk.Card(j)}
			w := rules.StartingOf(h).Top()
			if rankOf(h) != w {
				t.Fatalf("%v: got %v want %v", h, rankOf(h), w)
			}
		}
	}
}

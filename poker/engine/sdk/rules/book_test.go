package rules

import (
	"math/rand/v2"
	"os"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func mustLoad(t *testing.T, path string) *Book {
	t.Helper()
	src, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	b, err := Parse(path, src)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// playRing plays hands of a ring of bots, the engine checking every move,
// and returns each seat's net chips.
func playRing(t *testing.T, bots []sdk.Bot, hands int, seed uint64) []int {
	t.Helper()
	n := len(bots)
	r := rand.New(rand.NewPCG(seed, 9))
	rands := make([]*rand.Rand, n)
	for i := range rands {
		rands[i] = rand.New(rand.NewPCG(seed, uint64(i)))
	}
	net := make([]int, n)
	for h := 1; h <= hands; h++ {
		deck := make([]engine.Card, 52)
		for i := range deck {
			deck[i] = engine.Card(i)
		}
		r.Shuffle(len(deck), func(i, j int) { deck[i], deck[j] = deck[j], deck[i] })
		stacks := make([]int, n)
		for i := range stacks {
			stacks[i] = 10000
		}
		hand, err := engine.NewRingHand(stacks, h%n, 50, 100, deck[:engine.RingCards(n)])
		if err != nil {
			t.Fatal(err)
		}
		for !hand.Over() {
			seat := hand.ToAct()
			s := sdk.RingState(hand, h, seat, 100, rands[seat])
			if err := sdk.PlayRing(hand, bots[seat].Act(s)); err != nil {
				t.Fatalf("hand %d seat %d: %v", h, seat, err)
			}
		}
		for i, w := range hand.Won() {
			net[i] += w - (10000 - hand.Seats[i].Stack - 0)
		}
	}
	return net
}

func TestSmallBookPlays(t *testing.T) {
	b := mustLoad(t, "testdata/small.yaml")
	bot := New(b)
	var traces []string
	bot.OnDecision = func(d *Decision) { traces = append(traces, d.String()) }
	bots := []sdk.Bot{bot, sdk.Random{}, sdk.Random{}, sdk.Random{}, sdk.Random{}, sdk.Random{}}
	playRing(t, bots, 300, 1)
	if len(traces) == 0 {
		t.Fatal("the rules bot made no decisions")
	}
	matched := 0
	for _, f := range bot.Counts() {
		matched += f.Matched
	}
	if matched == 0 {
		t.Fatalf("no rule ever matched:\n%s", bot.CountsText())
	}
	t.Logf("%s\n%s", strings.Join(traces[:min(12, len(traces))], "\n"), bot.CountsText())
}

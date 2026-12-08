// Command cfr6eval plays a cfr-6 blueprint natively at six seats against
// five copies of a starter bot (or of itself), stacks reset every hand,
// and prints its win rate and how it plays: a quick look while training,
// not the league's measurement.
package main

import (
	"flag"
	"fmt"
	"math"
	"math/rand/v2"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6"
)

func main() {
	bpPath := flag.String("bp", "", "blueprint")
	opp := flag.String("opp", "dove", "dove, clam, shark, random or self")
	hands := flag.Int("hands", 20000, "hands")
	depth := flag.Int("bb", 200, "stacks in big blinds, reset every hand")
	seed := flag.Uint64("seed", 1, "seed")
	flag.Parse()
	data, err := os.ReadFile(*bpPath)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	bp, err := cfr6.ParseBlueprint(data)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	hero := cfr6.NewBot(bp)
	other := func() sdk.Bot {
		switch *opp {
		case "self":
			return cfr6.NewBot(bp)
		case "random":
			return sdk.Random{}
		}
		return bots.ByName[*opp]()
	}
	seats := make([]sdk.Bot, 6)
	r := rand.New(rand.NewPCG(*seed, 99))
	const block = 1000
	var sum, sum2, blockNet float64
	var blocks int
	var acts [4][4]int // round x kind, hero's
	var vpip, pfr int
	for hand := 1; hand <= *hands; hand++ {
		heroSeat, button := chairs(hand)
		for i := range seats {
			if i == heroSeat {
				seats[i] = hero
			} else {
				seats[i] = other()
			}
		}
		deck := r.Perm(52)
		cs := make([]engine.Card, engine.RingCards(6))
		for i := range cs {
			cs[i] = engine.Card(deck[i])
		}
		stacks := []int{0, 0, 0, 0, 0, 0}
		for i := range stacks {
			stacks[i] = *depth * 100
		}
		h, err := engine.NewRingHand(stacks, button, 50, 100, cs)
		if err != nil {
			panic(err)
		}
		in, raised := false, false
		for !h.Over() {
			seat := h.ToAct()
			s := sdk.RingState(h, hand, seat, 100, r)
			a := seats[seat].Act(s)
			if seat == heroSeat {
				acts[s.Round][a.Kind]++
				if s.Round == sdk.Preflop && (a.Kind == sdk.Call || a.Kind == sdk.Raise) {
					in = true
					raised = raised || a.Kind == sdk.Raise
				}
			}
			if err := sdk.PlayRing(h, a); err != nil {
				panic(err)
			}
		}
		if in {
			vpip++
		}
		if raised {
			pfr++
		}
		blockNet += float64(h.Won()[heroSeat]-h.Seats[heroSeat].Put) / 100
		if hand%block == 0 {
			x := blockNet / block * 100
			sum, sum2, blocks, blockNet = sum+x, sum2+x*x, blocks+1, 0
		}
	}
	mean := sum / float64(blocks)
	se := math.Sqrt((sum2/float64(blocks) - mean*mean) / float64(blocks-1))
	fmt.Printf("vs 5x %s, %d hands at %d bb: %+.1f ± %.1f bb/100 (SE over %d-hand blocks)\n", *opp, *hands, *depth, mean, se, block)
	fmt.Printf("VPIP %.1f%%  PFR %.1f%%  fallbacks %d of %d decisions (%.1f%%)\n", 100*float64(vpip)/float64(*hands),
		100*float64(pfr)/float64(*hands), hero.Fallbacks, hero.Decisions, 100*float64(hero.Fallbacks)/float64(hero.Decisions))
	for rd := 0; rd < 4; rd++ {
		t := 0
		for _, n := range acts[rd] {
			t += n
		}
		if t == 0 {
			continue
		}
		fmt.Printf("%-8v fold %4.1f%%  check %4.1f%%  call %4.1f%%  raise %4.1f%%  (%d)\n", sdk.Round(rd),
			100*float64(acts[rd][0])/float64(t), 100*float64(acts[rd][1])/float64(t), 100*float64(acts[rd][2])/float64(t), 100*float64(acts[rd][3])/float64(t), t)
	}
}

// chairs gives hero's chair and the button for a hand number. The button
// moves every six hands, so every 36 hands hero plays each chair at each
// position once.
func chairs(hand int) (hero, button int) { return hand % 6, (hand / 6) % 6 }

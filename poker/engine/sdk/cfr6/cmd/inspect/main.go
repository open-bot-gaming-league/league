// Command inspect prints a blueprint's first-in raise share by starting
// hand and seat: a sanity look, not a test.
package main

import (
	"fmt"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6"
)

func main() {
	data, err := os.ReadFile(os.Args[1])
	if err != nil {
		panic(err)
	}
	bp, err := cfr6.ParseBlueprint(data)
	if err != nil {
		panic(err)
	}
	names := []string{"UTG", "HJ", "CO", "BTN", "SB"}
	ranks := "23456789TJQKA"
	for pos := 0; pos < 5; pos++ {
		fmt.Printf("%s first in, raise %% (rows: high card; pairs on the diagonal, suited above):\n", names[pos])
		for hi := 12; hi >= 0; hi-- {
			for lo := 12; lo >= 0; lo-- {
				// suited when lo > hi in the grid's upper half
				a, b := hi, lo
				suited := lo > hi
				if suited {
					a, b = lo, hi
				}
				c1 := engine.Card(a*4 + 0)
				c2 := engine.Card(b*4 + 1)
				if suited {
					c2 = engine.Card(b*4 + 0)
				}
				if a == b {
					c2 = engine.Card(b*4 + 1)
				}
				st := firstIn(c1, c2, pos)
				in := cfr6.Abstract(&st, nil)
				p, ok := bp.Probs(in.Key())
				if !ok {
					fmt.Print("  -- ")
					continue
				}
				fmt.Printf(" %3d ", int(p[cfr6.R])*100/255)
			}
			fmt.Printf("  %c\n", ranks[hi])
		}
	}
}

// firstIn is six seats at 200 big blinds, button seat 0, everyone before
// pos (UTG=0) folded, and the hero's cards.
func firstIn(c1, c2 engine.Card, pos int) sdk.State {
	var cs []engine.Card
	used := map[engine.Card]bool{c1: true, c2: true}
	next := engine.Card(0)
	take := func() engine.Card {
		for used[next] {
			next++
		}
		used[next] = true
		return next
	}
	hero := (3 + pos) % 6 // UTG is seat 3 with the button at 0
	for seat := 0; seat < 6; seat++ {
		if seat == hero {
			cs = append(cs, c1, c2)
		} else {
			cs = append(cs, take(), take())
		}
	}
	for i := 0; i < 5; i++ {
		cs = append(cs, take())
	}
	h, err := engine.NewRingHand([]int{20000, 20000, 20000, 20000, 20000, 20000}, 0, 50, 100, cs)
	if err != nil {
		panic(err)
	}
	for i := 0; i < pos; i++ {
		if err := h.Play(engine.ActFold, 0); err != nil {
			panic(err)
		}
	}
	return sdk.RingState(h, 1, h.ToAct(), 100, nil)
}

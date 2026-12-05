package rules

import (
	"math/rand/v2"
	"os"
	"slices"
	"sort"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// classOrderByMonteCarlo ranks the 169 classes by equity against one
// random hand: 1,500 deals each from one fixed PCG stream, then a sort
// by equity (worst first). classOrder is its output, kept as a literal so
// that a bot does not spend a quarter of a million hand evaluations
// computing it at load.
func classOrderByMonteCarlo() []string {
	rng := rand.New(rand.NewPCG(1, 2))
	type class struct {
		name string
		eq   float64
	}
	var classes []class
	for ra := 12; ra >= 0; ra-- {
		for rb := ra; rb >= 0; rb-- {
			for _, suited := range []bool{true, false} {
				if ra == rb && suited {
					continue
				}
				a, b := sdk.Card(ra*4), sdk.Card(rb*4+1)
				if suited {
					b = sdk.Card(rb * 4)
				}
				win := 0.0
				const trials = 1500
				for range trials {
					deck := rng.Perm(52)
					var opp, board []sdk.Card
					for _, x := range deck {
						c := sdk.Card(x)
						if c == a || c == b {
							continue
						}
						if len(opp) < 2 {
							opp = append(opp, c)
						} else if len(board) < 5 {
							board = append(board, c)
						} else {
							break
						}
					}
					me := strength(append([]sdk.Card{a, b}, board...))
					them := strength(append(opp, board...))
					switch {
					case me > them:
						win++
					case me == them:
						win += 0.5
					}
				}
				classes = append(classes, class{className(a, b), win / trials})
			}
		}
	}
	sort.Slice(classes, func(i, j int) bool { return classes[i].eq < classes[j].eq })
	out := make([]string, len(classes))
	for i, c := range classes {
		out[i] = c.name
	}
	return out
}

// TestClassOrderIsTheMonteCarlo regenerates classOrder. With
// RULES_PRINT_CLASSES=1 it prints the literal instead of comparing.
func TestClassOrderIsTheMonteCarlo(t *testing.T) {
	got := classOrderByMonteCarlo()
	if os.Getenv("RULES_PRINT_CLASSES") == "1" {
		t.Logf("var classOrder = [...]string{%q}", strings.Join(got, `", "`))
		return
	}
	if !slices.Equal(got, classOrder[:]) {
		t.Fatalf("classOrder differs from the Monte Carlo:\n got %q\nwant %q", got, classOrder)
	}
}

func TestClassOrderCoversEveryStartingHand(t *testing.T) {
	seen := map[string]bool{}
	total := 0
	for _, name := range classOrder {
		if seen[name] {
			t.Fatalf("%s twice", name)
		}
		seen[name] = true
		total += combos(name)
	}
	if len(seen) != 169 || total != 1326 {
		t.Fatalf("%d classes, %d combos: want 169 and 1326", len(seen), total)
	}
	for a := range sdk.Card(52) {
		for b := a + 1; b < 52; b++ {
			if !seen[className(a, b)] {
				t.Fatalf("%v%v: class %s missing", a, b, className(a, b))
			}
		}
	}
	if classOrder[len(classOrder)-1] != "AA" || classOrder[0] != "32o" {
		t.Fatalf("best %s, worst %s: want AA and 32o", classOrder[len(classOrder)-1], classOrder[0])
	}
}

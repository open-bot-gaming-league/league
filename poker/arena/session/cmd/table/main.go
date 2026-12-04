// Command table plays one 6-seat table of sample players and prints every
// hand, amounts in big blinds with chips beside them.
//
//	go run ./session/cmd/table -seed 7 -hands 10
package main

import (
	"flag"
	"fmt"
	"os"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine"
)

func main() {
	seed := flag.Uint64("seed", 1, "the table's seed")
	hands := flag.Int("hands", 10, "hands to play")
	quiet := flag.Bool("q", false, "print only the result")
	flag.Parse()
	players := []session.Player{session.Random{}, session.Random{}, session.Random{}, session.Caller{}, session.Random{}, session.Random{}}
	cfg := session.Config{Seed: *seed, Players: players, HandCap: *hands}
	if !*quiet {
		cfg.OnHand = printHand
	}
	res, err := session.Play(cfg)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Printf("%d hands, seed %d\n", res.Hands, *seed)
	for i := range res.Net {
		fmt.Printf("  seat %d %-8T net %s, %d rebuys\n", i, players[i], amt(res.Net[i]), res.Rebuys[i])
	}
}

// amt is chips as big blinds, with the chips beside them.
func amt(c int) string { return fmt.Sprintf("%+.2f bb (%d)", float64(c)/session.BigBlind, c) }

func bb(c int) string { return fmt.Sprintf("%g bb", float64(c)/session.BigBlind) }

var rounds = []string{"preflop", "flop", "turn", "river"}

func printHand(r session.HandRecord) {
	h := r.Ring
	fmt.Printf("Hand %d, button seat %d\n", r.Hand, r.Button)
	var holes []string
	for i, s := range h.Seats {
		holes = append(holes, fmt.Sprintf("%d:%v%v", i, s.Hole[0], s.Hole[1]))
	}
	fmt.Printf("  holes %s\n", strings.Join(holes, " "))
	round, bet := -1, false
	for _, a := range h.Log {
		if a.Round != round {
			round, bet = a.Round, a.Round == 0 // preflop the blinds are the bet
			fmt.Printf("  %s\n", rounds[round])
		}
		what := map[engine.ActionKind]string{engine.ActFold: "folds", engine.ActCheck: "checks"}[a.Kind]
		switch a.Kind {
		case engine.ActCall:
			what = "calls " + bb(a.Cost)
		case engine.ActBet:
			what = "raises to " + bb(a.To)
			if !bet {
				what = "bets " + bb(a.To)
			}
			bet = true
		}
		if a.AllIn {
			what += ", all-in"
		}
		fmt.Printf("    seat %d %s\n", a.Seat, what)
	}
	if h.Showdown() {
		fmt.Printf("  board %v, showdown\n", h.Board())
	}
	for i, x := range r.Net {
		if x > 0 {
			fmt.Printf("  seat %d wins %s\n", i, amt(x))
		}
	}
}

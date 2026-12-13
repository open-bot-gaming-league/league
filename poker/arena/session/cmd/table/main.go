// Command table plays one 6-seat table and prints every hand, amounts in
// big blinds with chips beside them. Seat 0 is the challenger.
//
//	go run ./session/cmd/table -seed 7 -hands 10
//
// With -wasm the seats are wasm bots, each a ring module's .wasm file or a
// Go bot's package directory (built here as a ring module), and the table prints each seat's arena
// report: fuel, memory and any fault. A defender that faults stands up and
// a fresh draw from the same six takes its chair.
//
//	go run ./session/cmd/table -hands 200 -q -wasm testdata/guests/caller,testdata/guests/raiser,testdata/guests/caller,testdata/guests/raiser,testdata/guests/caller,testdata/guests/raiser
package main

import (
	"flag"
	"fmt"
	"os"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func main() {
	seed := flag.Uint64("seed", 1, "the table's seed")
	hands := flag.Int("hands", 10, "hands to play")
	quiet := flag.Bool("q", false, "print only the result")
	wasm := flag.String("wasm", "", "six wasm bots, comma-separated: .wasm files or Go bot package directories")
	flag.Parse()
	players := []sdk.Bot{session.Random{}, session.Random{}, session.Random{}, session.Caller{}, session.Random{}, session.Random{}}
	names := []string{"Random", "Random", "Random", "Caller", "Random", "Random"}
	cfg := session.Config{Seed: *seed, HandCap: *hands}
	if *wasm != "" {
		names = strings.Split(*wasm, ",")
		progs, err := load(names)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		players = players[:0]
		for _, p := range progs {
			players = append(players, seat(p))
		}
		cfg.Replace = func(k int) (sdk.Bot, error) {
			i := session.Draw(*seed, k, len(progs))
			names = append(names, names[i])
			return seat(progs[i]), nil
		}
	}
	cfg.Players = players
	if !*quiet {
		cfg.OnHand = printHand
	}
	res, err := session.Play(cfg)
	for _, e := range res.Entries {
		if b, ok := e.Player.(*arena.Bot); ok {
			b.Close()
		}
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Printf("%d hands, seed %d, stopped: %s\n", res.Hands, *seed, res.Stopped)
	for i, e := range res.Entries {
		role := "defender"
		if e.Challenger {
			role = "challenger"
		}
		fmt.Printf("  seat %d %-14s %-10s hands %d-%d, net %s, %d rebuys\n", e.Chair, names[i], role, e.From, e.To, amt(e.Net), e.Rebuys)
		if b, ok := e.Player.(*arena.Bot); ok {
			r := b.Report()
			fmt.Printf("    %d decisions, %d forfeited; fuel %.3g to load, %.3g in decisions (most in one %.3g); memory %d MiB\n",
				r.Decisions, r.Forfeited(), float64(r.StartFuel), float64(r.Fuel), float64(r.MaxDecisionFuel), r.MemoryBytes>>20)
			if r.Fault != nil {
				fmt.Printf("    stood up: %v\n", r.Fault)
			}
		}
	}
}

// load builds or reads each bot and compiles it, once per distinct name.
func load(names []string) ([]*arena.Program, error) {
	if len(names) != 6 {
		return nil, fmt.Errorf("table: -wasm needs six bots, not %d", len(names))
	}
	byName := map[string]*arena.Program{}
	var ps []*arena.Program
	for _, n := range names {
		if byName[n] == nil {
			var wasm []byte
			var err error
			if strings.HasSuffix(n, ".wasm") {
				wasm, err = os.ReadFile(n)
			} else {
				wasm, err = session.Build(n)
			}
			if err != nil {
				return nil, fmt.Errorf("table: %s: %w", n, err)
			}
			if byName[n], err = arena.Compile(wasm); err != nil {
				return nil, fmt.Errorf("table: %s: %w", n, err)
			}
		}
		ps = append(ps, byName[n])
	}
	return ps, nil
}

// seat loads a bot for the ring; a host failure ends the command.
func seat(p *arena.Program) sdk.Bot {
	b, err := session.Seat(p, nil)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	return b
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

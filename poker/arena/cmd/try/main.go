// Command try plays a wasm bot the way the league runs it, in the arena
// sandbox, and prints what the sandbox saw: faults, forfeits, fuel,
// memory, output. By default it plays the bot as a session does: at a
// six-seat table with a ring seat's limits, against the five beginner
// fish (session-pool.json), built here from their source. It exits 1,
// refusing the bot, if the bot stopped (a fault) or any of its decisions
// was played for it (an illegal move or an error): fix those before you
// submit.
//
//	GOTOOLCHAIN=go1.27.3 go run ./cmd/try mybot.wasm
//	GOTOOLCHAIN=go1.27.3 go run ./cmd/try mybot.wasm -hands 2000 -seed 7 -data ./mydata -fish-data ./fishdata
//
// The table stops at -hands or after -clock of play (60 s if not given),
// whichever comes first, and says which. The clock makes the number of
// hands depend on the machine's speed, so the same seed can play fewer
// hands, and a different result, on a busy machine; -clock 0 turns it off
// and plays every hand asked for.
//
// Piranha's and Sturgeon's data are a download: -fish-data is a folder
// holding piranha/ and sturgeon/ with their files. A fish that does not
// start (its data missing, say) is left out, and its chairs drawn from
// the others.
//
// -seats 2 is the heads-up check: the bot plays a match against each of
// the starter bots (and the house bots, if downloaded) with the league's
// limits, and its row of the matrix is printed:
//
//	GOTOOLCHAIN=go1.27.3 go run ./cmd/try mybot.wasm -seats 2 -vs dove,clam,shark,turtle,ox -hands 20000
//
// The arena's wasm runtime (wasmtime-go) does not link under Go 1.27.4 yet
// (golang/go#83126); GOTOOLCHAIN=go1.27.3 makes go download and use 1.27.3.
// Build the bot first, with any Go (see package wasmbot); -tags obgl_ring
// makes it a six-seat (ring) module:
//
//	GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o mybot.wasm .
//
// Run it from poker/arena, the Go module's root.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"os"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots"
)

func main() {
	log.SetFlags(0)
	if err := run(os.Args[1:], os.Stdout); err != nil {
		log.Fatal(err)
	}
}

// outputShown is how much of the bot's output is printed.
const outputShown = 2 << 10

func run(args []string, w io.Writer) error {
	fs := flag.NewFlagSet("try", flag.ContinueOnError)
	seats := fs.Int("seats", 6, "6: a session's six-seat table against the beginner fish; 2: heads-up matches")
	vs := fs.String("vs", "dove,clam,shark", "with -seats 2, the opponents, by id, comma-separated: dove, clam, shark, and turtle, ox once downloaded")
	hands := fs.Int("hands", 0, "the table's hands (1,000 if not given); with -seats 2, hands per opponent, every deal played twice, seats swapped (20,000)")
	seed := fs.Uint64("seed", 1, "seed: the same seed plays the same cards and the same random choices")
	data := fs.String("data", "", "the bot's data directory, mounted read-only at /data")
	fishData := fs.String("fish-data", "", "a folder holding the beginner fish's data: piranha/ and sturgeon/")
	clock := fs.Duration("clock", session.TableSeconds*time.Second, "the six-seat table stops after this much play (whole seconds with a unit: 60s, 2m), if -hands haven't all been played; 0: no clock, every hand is played")
	// The file may come before the flags or after them.
	var path string
	if len(args) > 0 && !strings.HasPrefix(args[0], "-") {
		path, args = args[0], args[1:]
	}
	if err := fs.Parse(args); err != nil {
		return err
	}
	if path == "" && fs.NArg() == 1 {
		path = fs.Arg(0)
	} else if path == "" || fs.NArg() > 0 {
		return errors.New("usage: try bot.wasm [-hands n] [-clock 60s] [-seed n] [-data dir] [-fish-data dir] | try bot.wasm -seats 2 [-vs ids] [-hands n] [-seed n] [-data dir]")
	}
	given := map[string]bool{}
	fs.Visit(func(f *flag.Flag) { given[f.Name] = true })
	switch {
	case *seats == 6 && given["vs"]:
		return errors.New("-vs is for heads-up matches: give -seats 2 with it")
	case *seats == 2 && given["fish-data"]:
		return errors.New("-fish-data is for the six-seat table: drop -seats 2")
	case *seats == 2 && given["clock"]:
		return errors.New("-clock is for the six-seat table: drop -seats 2")
	case *seats == 6 && (*clock < 0 || *clock%time.Second != 0):
		return fmt.Errorf("-clock %v: whole seconds, or 0 for no clock", *clock)
	case *seats == 6:
		if !given["hands"] {
			*hands = 1_000
		}
		return ring(w, path, *data, *fishData, *hands, int(*clock/time.Second), *seed)
	case *seats != 2:
		return fmt.Errorf("-seats %d: 6 or 2", *seats)
	case !given["hands"]:
		*hands = 20_000
	}
	wasm, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	p, err := arena.Compile(wasm)
	if err != nil {
		return fmt.Errorf("%s: %w", path, err)
	}
	cfg := arena.Config{}
	if *data != "" {
		root, err := os.OpenRoot(*data)
		if err != nil {
			return err
		}
		defer root.Close()
		cfg.Data = root.FS()
	}
	lim := arena.DefaultLimits()
	fmt.Fprintf(w, "%s (sha256 %.12s), %d hands an opponent, seed %d\n", path, p.SHA256(), *hands, *seed)
	fmt.Fprintf(w, "limits: %d MiB memory; %.3g fuel a decision at most, the budget growing %.3g a decision; %v a decision; load %.3g fuel, %v\n\n",
		lim.MemoryBytes>>20, float64(lim.DecisionFuel), float64(lim.FuelPerDecision), lim.DecisionTimeout, float64(lim.StartFuel), lim.StartTimeout)
	var shown bool
	for _, id := range split(*vs) {
		opp, name, done, err := opponent(id)
		if err != nil {
			return err
		}
		b, err := p.Start(cfg)
		if err != nil {
			done()
			return err
		}
		start := time.Now()
		res, err := sdk.Match(b, opp, *hands, *seed)
		wall := time.Since(start)
		r := b.Report()
		b.Close()
		done()
		if err != nil {
			return fmt.Errorf("vs %s: %w", name, err)
		}
		fmt.Fprintf(w, "vs %-7s %+7.1f ± %.1f bb/100  (%v)\n", name, res.BBPer100, res.SE, wall.Round(time.Millisecond))
		report(w, r)
		if !shown && len(r.Output) > 0 {
			defer func(out []byte, total int64) {
				fmt.Fprintf(w, "\nthe bot's output, vs %s (first %d of %d bytes):\n%s\n", name, min(len(out), outputShown), total, out[:min(len(out), outputShown)])
			}(r.Output, r.OutputBytes)
			shown = true
		}
	}
	return nil
}

func report(w io.Writer, r arena.Report) {
	if r.Fault != nil {
		fmt.Fprintf(w, "    STOPPED: %v\n", r.Fault)
	}
	if r.Forfeited() > 0 {
		fmt.Fprintf(w, "    %d of %d decisions played for it (%d illegal, %d errors); first: %s\n", r.Forfeited(), r.Decisions, r.Illegal, r.Errors, r.FirstError)
	}
	perDecision := uint64(0)
	if r.Decisions > 0 {
		perDecision = r.Fuel / uint64(r.Decisions)
	}
	fmt.Fprintf(w, "    fuel %.3g a decision (most %.3g), load %.3g in %v; memory %d MiB; read %d B in %d calls (%v); output %d B\n",
		float64(perDecision), float64(r.MaxDecisionFuel), float64(r.StartFuel), r.StartTime.Round(time.Millisecond),
		r.MemoryBytes>>20, r.ReadBytes, r.ReadCalls, r.ReadTime.Round(time.Millisecond), r.OutputBytes)
}

// opponent is a native starter or house bot.
func opponent(id string) (sdk.Bot, string, func(), error) {
	if newBot, ok := bots.ByName[id]; ok {
		return newBot(), bots.Names[id], func() {}, nil
	}
	h, err := sdk.LoadHouseByID(id)
	if err != nil {
		return nil, "", nil, err
	}
	return h, sdk.Houses().Bots[id].Name, func() { h.Close() }, nil
}

func split(list string) []string {
	var ids []string
	for _, id := range strings.Split(list, ",") {
		if id = strings.TrimSpace(id); id != "" {
			ids = append(ids, id)
		}
	}
	return ids
}

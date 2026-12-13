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

	"github.com/open-bot-gaming-league/league/poker/arena/session"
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
	hands := fs.Int("hands", 1_000, "the table's hands")
	seed := fs.Uint64("seed", 1, "seed: the same seed plays the same cards and the same random choices")
	data := fs.String("data", "", "the bot's data directory, mounted read-only at /data")
	fishData := fs.String("fish-data", "", "a folder holding the beginner fish's data: piranha/ and sturgeon/")
	clock := fs.Duration("clock", session.TableSeconds*time.Second, "the table stops after this much play (whole seconds with a unit: 60s, 2m), if -hands haven't all been played; 0: no clock, every hand is played")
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
		return errors.New("usage: try bot.wasm [-hands n] [-clock 60s] [-seed n] [-data dir] [-fish-data dir]")
	}
	if *clock < 0 || *clock%time.Second != 0 {
		return fmt.Errorf("-clock %v: whole seconds, or 0 for no clock", *clock)
	}
	return ring(w, path, *data, *fishData, *hands, int(*clock/time.Second), *seed)
}

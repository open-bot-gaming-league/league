package session

import (
	"io/fs"
	"math/rand/v2"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// A wasm bot's load runs under fuel, so that whether it loads does not
// depend on the machine, with the wall clock as a looser backstop.
const (
	// StartFuel is about 10 s of a Go bot's work at 12 fuel a nanosecond.
	// A house bot's load takes 73e9.
	StartFuel = 120_000_000_000
	// StartTimeout is the wall-clock backstop for the load.
	StartTimeout = 30 * time.Second
)

// FuelPerDecision is the fuel a ring seat's budget gains at each decision:
// the league's Lightweight class, 100 million a decision, banked. The bank
// has no cap: fuel a bot does not spend carries over to later decisions
// without limit. The ceiling is on any one decision, which may spend at
// most the arena's DecisionFuel (1e9), also the budget at the start.
const FuelPerDecision = 100_000_000

// Limits are a ring seat's arena limits, the Lightweight class: the
// arena's defaults but for the load and the fuel a decision adds.
func Limits() arena.Limits {
	return arena.Limits{StartFuel: StartFuel, StartTimeout: StartTimeout, FuelPerDecision: FuelPerDecision}
}

// Seat loads p, with its data (nil for none), as a bot for a ring table:
// a module that fails to load, a heads-up one among them, is a bot with a
// Fault, which stands up before it plays a hand. Close it when the table is
// done.
func Seat(p *arena.Program, data fs.FS) (*arena.Bot, error) {
	return p.Start(arena.Config{Data: data, Ring: true, Limits: Limits()})
}

// RingTag is the build tag that makes a Go bot a ring module (package
// wasmbot); a default build is heads-up, and a ring refuses it.
const RingTag = "obgl_ring"

// Build compiles the Go bot in package directory dir as a ring module.
func Build(dir string) ([]byte, error) { return arena.Build(dir, "-tags", RingTag) }

// replaceStream is where a table seed's replacement draws start.
const replaceStream = 2 << 32

// Draw is which of n defenders in a pool is the table's kth replacement:
// a function of the table's seed and k alone.
func Draw(seed uint64, k, n int) int {
	return rand.New(rand.NewPCG(seed, replaceStream+uint64(k))).IntN(n)
}

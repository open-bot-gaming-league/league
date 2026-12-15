package session

import (
	"fmt"
	"io/fs"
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

// FuelPerDecision is the fuel a ring seat's budget gains at each decision.
// A ring seat's budget is 100 million a decision, banked. The bank
// has no cap: fuel a bot does not spend carries over to later decisions
// without limit. The ceiling is on any one decision, which may spend at
// most the arena's DecisionFuel (1e9), also the budget at the start.
const FuelPerDecision = 100_000_000

// Limits are a ring seat's arena limits: the arena's defaults but for the
// load and the fuel a decision adds.
func Limits() arena.Limits {
	return arena.Limits{StartFuel: StartFuel, StartTimeout: StartTimeout, FuelPerDecision: FuelPerDecision}
}

// Seat loads p, with its data (nil for none), as a bot for a ring table:
// a module that fails to load, a heads-up one among them, is a bot with a
// Fault, which stands up before it plays a hand. Close it when the table is
// done.
func Seat(p *arena.Program, data fs.FS) (*arena.Bot, error) { return SeatWithin(p, data, 0) }

// SeatWithin is Seat with the bot's wasm memory limited to memory bytes
// (0: all a seat holds). A seat holds a bot's memory and its data together
// (SeatMemory), so the limit is never more than the seat less the size of
// the data it is given (MemoryFor): the data as staged, whatever a plan
// said of it. Data that fills the seat is an error (*DataTooLarge).
func SeatWithin(p *arena.Program, data fs.FS, memory uint64) (*arena.Bot, error) {
	size, err := DataBytes(data)
	if err != nil {
		return nil, err
	}
	most := MemoryFor(size)
	if most == 0 {
		return nil, &DataTooLarge{Bytes: size}
	}
	l := Limits()
	l.MemoryBytes = most
	if memory != 0 {
		l.MemoryBytes = min(memory, most)
	}
	return p.Start(arena.Config{Data: data, Ring: true, Limits: l})
}

// DataBytes is the size of every file in data (nil: none), in bytes.
func DataBytes(data fs.FS) (uint64, error) {
	if data == nil {
		return 0, nil
	}
	var n uint64
	err := fs.WalkDir(data, ".", func(name string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		info, err := fs.Stat(data, name) // a file's own size, through a link
		if err != nil {
			return err
		}
		n += uint64(info.Size())
		return nil
	})
	if err != nil {
		return 0, fmt.Errorf("session: the size of a bot's data: %w", err)
	}
	return n, nil
}

// DataTooLarge is a bot whose data leaves its seat no memory: Bytes of
// data, the seat holds SeatMemory in all.
type DataTooLarge struct{ Bytes uint64 }

func (e *DataTooLarge) Error() string {
	return fmt.Sprintf("its data, %d bytes, fills the %d MiB a seat holds for its memory and data together", e.Bytes, SeatMemory()>>20)
}

// RingTag is the build tag that makes a Go bot a ring module (package
// wasmbot); a default build is heads-up, and a ring refuses it.
const RingTag = "obgl_ring"

// Build compiles the Go bot in package directory dir as a ring module.
func Build(dir string) ([]byte, error) { return arena.Build(dir, "-tags", RingTag) }

// Draw is which of n defenders in a pool is the table's kth replacement:
// a function of the table's seed and k alone (seeds.go).
func Draw(seed uint64, k, n int) int {
	return stream(seed, "replace", uint64(k)).IntN(n)
}

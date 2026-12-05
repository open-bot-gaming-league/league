package session

import "fmt"

// A session's memory is reserved before it plays, so that no bot can run
// the job out of memory: the challenger at each of its tables gets the
// whole of a seat's limit, and each defender its own measured need with
// room to spare, as its seats' hard limit (Entrant.Memory). The number of
// tables is then as many as the job's memory holds, up to MaxTables.
const (
	// MaxTables is the most tables a session plays at once.
	MaxTables = 8
	// Overhead is the job's own memory besides its seats: the runtime, the
	// engine, the compiled modules, the records and hand logs it buffers.
	// Measured at 0.31 GB beside 8 tables of six neural players (2.18 GB
	// peak in all); this leaves room for bigger modules and more tables.
	Overhead = 1 << 30
	// DefenderFloor is the least a defender is reserved.
	DefenderFloor = 64 << 20
)

// SeatMemory is a seat's wasm memory limit: the plan's, and the
// challenger's reservation.
func SeatMemory() uint64 { return Limits().Filled().MemoryBytes }

// Reserve is a defender's memory reservation from its peak, the most
// memory it was seen to use (0 if it has never been measured): half again
// its peak, at least DefenderFloor, at most SeatMemory; SeatMemory if its
// peak is not known.
func Reserve(peak uint64) uint64 {
	limit := SeatMemory()
	if peak == 0 || peak >= limit/3*2 {
		return limit
	}
	return max(peak+peak/2, DefenderFloor)
}

// Tables is how many tables a session plays in memory bytes, data bytes of
// which hold the bots' data (on the job's in-memory disk), with
// defenders reserved as given: each table reserves SeatMemory for the
// challenger and the largest reservation for each other chair (a faulted
// defender's replacement is drawn from the whole pool). At most want and
// MaxTables; an error if not even one table fits.
func Tables(memory, data uint64, want int, defenders []uint64) (int, error) {
	if want < 1 || len(defenders) == 0 {
		return 0, fmt.Errorf("session: %d tables wanted, %d defenders", want, len(defenders))
	}
	most := uint64(0)
	for _, r := range defenders {
		most = max(most, r)
	}
	table := SeatMemory() + uint64(Seats-1)*most
	if memory < Overhead+data+table {
		return 0, fmt.Errorf("session: one table needs %d MiB (%d MiB with the job's own and the data), the job has %d MiB",
			table>>20, (Overhead+data+table)>>20, memory>>20)
	}
	return min(want, MaxTables, int((memory-Overhead-data)/table)), nil
}

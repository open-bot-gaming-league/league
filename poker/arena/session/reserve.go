package session

import "fmt"

// A session's memory is reserved before it plays, so that no bot can run
// the job out of memory: each bot gets its own measured need with room to
// spare, as its seats' hard limit (Entrant.Memory): the challenger from its
// peak when it was checked (Measure; ChallengerReserve), each defender
// from the most it was seen to use (Reserve). A bot never measured gets
// the whole of a seat's limit. The number of tables is then as many as the
// job's memory holds, up to MaxTables.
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
	// ChallengerFloor is the least a measured challenger is reserved: its
	// peak was seen over one short table, and a bot's memory can grow
	// over a session's longer ones.
	ChallengerFloor = 256 << 20
)

// SeatMemory is what a seat holds, its bot's wasm memory and its data
// together: the plan's limit. On Cloud Run a bot's data is on a disk that
// is memory, so the two are one budget.
func SeatMemory() uint64 { return Limits().Filled().MemoryBytes }

// MemoryFor is the wasm memory a seat leaves a bot with data bytes of
// data: SeatMemory less its data, 0 if the data fills the seat.
func MemoryFor(data uint64) uint64 {
	if data >= SeatMemory() {
		return 0
	}
	return SeatMemory() - data
}

// Reserve is a defender's memory reservation from its peak, the most
// memory it was seen to use (0 if it has never been measured), and its
// data's size: half again its peak, at least DefenderFloor, at most the
// seat's memory less its data (MemoryFor); all of that if its peak is not
// known.
func Reserve(peak, data uint64) uint64 {
	limit := MemoryFor(data)
	if peak == 0 || peak >= limit/3*2 {
		return limit
	}
	return min(max(peak+peak/2, DefenderFloor), limit)
}

// ChallengerReserve is a challenger's memory reservation from its peak
// when it was checked (Measure; 0: not measured) and its data's size:
// twice its peak, at least ChallengerFloor, at most the seat's memory less
// its data (MemoryFor); all of that if it was not measured.
// The margin is wide because the reservation is its seats' hard limit and
// a bot that outgrows it faults: it holds until a table whose challenger
// outgrows its reservation ends without blaming the bot, and the
// session's plan is made again with the new peak; the margin can then
// be close to the peak.
func ChallengerReserve(peak, data uint64) uint64 {
	limit := MemoryFor(data)
	if peak == 0 || peak >= limit/2 {
		return limit
	}
	return min(max(2*peak, ChallengerFloor), limit)
}

// Tables is how many tables a session plays in memory bytes, data bytes of
// which hold the bots' data (on the job's in-memory disk), with the
// challenger and the defenders reserved as given: each table reserves the
// challenger's for its chair and the largest defender's for each other
// chair (a faulted defender's replacement is drawn from the whole pool).
// At most want and MaxTables; an error if not even one table fits.
func Tables(memory, data uint64, want int, challenger uint64, defenders []uint64) (int, error) {
	if want < 1 || len(defenders) == 0 {
		return 0, fmt.Errorf("session: %d tables wanted, %d defenders", want, len(defenders))
	}
	most := uint64(0)
	for _, r := range defenders {
		most = max(most, r)
	}
	table := challenger + uint64(Seats-1)*most
	if memory < Overhead+data+table {
		return 0, fmt.Errorf("session: one table needs %d MiB (%d MiB with the job's own and the data), the job has %d MiB",
			table>>20, (Overhead+data+table)>>20, memory>>20)
	}
	return min(want, MaxTables, int((memory-Overhead-data)/table)), nil
}

package session

import (
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// How a submitted bot's memory is measured when it is checked: it plays
// MeasureHands hands at a table of its own against house bots, with all
// the memory a table gives it (a seat less its data: MemoryFor), and the
// most wasm memory it used is its peak, from which its sessions reserve
// its memory. A bot that stops near that limit saying it ran out of
// memory, or whose module starts with more memory than its data leaves,
// is refused.
const (
	MeasureHands = 200
	measureSeed  = 1
)

// Measure plays the bot p, with its data in dataDir ("" for none), at
// chair 0 of a table of MeasureHands hands, with house filling the other
// chairs in turn (each started afresh; a defender that faults or busts is
// replaced the same way, and closed as it stands up), under a ring seat's
// limits. It returns the bot's Measurement, or, as why, the reason it has
// none: it stopped (a trap, a deadline, ...), which leaves its peak a
// lower bound. A bot that cannot play is a *Refused error, its Reason
// saying why: its constructor returned an error (with its data there),
// or it caught a failed allocation and returned it as one; it stopped
// near its memory limit saying it ran out (OutOfMemory; a stop there that
// says nothing is not a refusal); its module starts with more memory than
// its data leaves (TooLittleMemory); or its data leaves it none. Any other
// err is the measurement's own failure: no house bot, the data or a house
// bot that would not load.
func Measure(p *arena.Program, dataDir string, house []*Module) (m Measurement, why string, err error) {
	if len(house) == 0 {
		return m, "", fmt.Errorf("session: no house bots to measure against")
	}
	var data arena.Files
	if dataDir != "" {
		if data, err = dataFiles(dataDir); err != nil {
			return m, "", fmt.Errorf("session: the data to measure with: %w", err)
		}
	}
	size, err := DataBytes(data)
	if err != nil {
		return m, "", err
	}
	if err := Fits(p, size); err != nil {
		return m, "", err
	}
	bot, err := SeatWithin(p, data, 0)
	var big *DataTooLarge
	if errors.As(err, &big) {
		return m, "", &Refused{Reason: big.Error()}
	}
	if err != nil {
		return m, "", err
	}
	if f := bot.Report().Fault; f != nil && f.Kind == arena.FaultStart {
		bot.Close()
		return m, "", &Refused{Reason: "it would not start: " + f.Detail}
	}
	players := []sdk.Bot{bot}
	// Every bot started is closed: a defender as it stands up (Retire),
	// so the replaced ones hold no memory; the rest when the table ends.
	open := map[*arena.Bot]bool{bot: true}
	defer func() {
		for b := range open {
			b.Close()
		}
	}()
	retire := func(p sdk.Bot) {
		if b, ok := p.(*arena.Bot); ok && b != bot && open[b] {
			b.Close()
			delete(open, b)
		}
	}
	next := 0
	defender := func() (sdk.Bot, error) {
		b, err := house[next%len(house)].Start()
		next++
		if err != nil {
			return nil, err
		}
		open[b] = true
		return b, nil
	}
	for len(players) < Seats {
		b, err := defender()
		if err != nil {
			return m, "", fmt.Errorf("session: a house bot to measure against: %w", err)
		}
		players = append(players, b)
	}
	_, err = Play(Config{Seed: measureSeed, Players: players, Challenger: 0, HandCap: MeasureHands,
		ReplaceBusted: true, Replace: func(int) (sdk.Bot, error) { return defender() }, Retire: retire})
	if err != nil {
		return m, "", fmt.Errorf("session: the table to measure at: %w", err)
	}
	r := bot.Report()
	switch {
	case r.Fault != nil && r.Fault.Kind == arena.FaultMemory && strings.Contains(r.Fault.Detail, saidOutOfMemory):
		return m, "", &Refused{Reason: OutOfMemory(size)}
	case r.Fault != nil:
		return m, fmt.Sprintf("it stopped in the check (%s: %s)", r.Fault.Kind, r.Fault.Detail), nil
	}
	m.Peak = r.MemoryBytes
	if r.Decisions > 0 {
		m.Decision = r.DecisionTime / time.Duration(r.Decisions)
	}
	return m, "", nil
}

// Measurement is what Measure saw of a bot: its peak wasm memory, and the
// wall time it took a decision on average, from which a session predicts
// how fast its tables play (the slowest seats set a table's pace). The
// time is this machine's, not the one the session runs on.
type Measurement struct {
	Peak     uint64
	Decision time.Duration
}

// Refused is Measure's answer for a bot that cannot play, Reason saying
// why in a sentence a coach can act on.
type Refused struct{ Reason string }

func (r *Refused) Error() string { return r.Reason }

// saidOutOfMemory is what a Go bot's runtime writes as it aborts when it
// cannot grow its memory; the arena keeps a bot's last such line in its
// fault's detail. A memory fault is the arena's inference from where the
// bot stopped (within its slack of the cap); that alone refuses no bot. A
// stop there with this line, which the bot itself wrote, does: guest-
// reported, at a host-observed place, not verified.
const saidOutOfMemory = "the bot said: fatal error: out of memory"

// OutOfMemory is why a bot with data bytes of data is refused when it
// stopped near its memory limit in the check, saying it ran out.
func OutOfMemory(data uint64) string {
	const said = "it stopped near its memory limit in the check, saying it ran out of memory"
	if data == 0 {
		return fmt.Sprintf("%s: it has the %d MiB a table gives a bot's memory and data together", said, SeatMemory()>>20)
	}
	return fmt.Sprintf("%s: its %d MiB of data leave it %d MiB of memory, of the %d MiB a table gives a bot's memory and data together",
		said, mib(data), MemoryFor(data)>>20, SeatMemory()>>20)
}

// Fits is nil if the module p can start beside data bytes of data: the
// memory its module starts with is no more than what the data leaves
// (MemoryFor). If not, a *Refused saying so (TooLittleMemory). It runs
// nothing, so it also checks a bot whose data a check does not stage.
func Fits(p *arena.Program, data uint64) error {
	if least := p.MemoryMinimum(); least > MemoryFor(data) {
		return &Refused{Reason: TooLittleMemory(data, least)}
	}
	return nil
}

// TooLittleMemory is why a bot with data bytes of data is refused when
// its module starts with least bytes of memory, more than its data leaves.
func TooLittleMemory(data, least uint64) string {
	return fmt.Sprintf("its module starts with %d MiB of memory, and its %d MiB of data leave it %d MiB, of the %d MiB a table gives "+
		"a bot's memory and data together: it could start at no table", mib(least), mib(data), MemoryFor(data)>>20, SeatMemory()>>20)
}

// mib is n bytes in MiB, rounded up: never "0 MiB" of something it has.
func mib(n uint64) uint64 { return (n + 1<<20 - 1) >> 20 }

package session

import (
	"fmt"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// How a submitted bot's memory is measured when it is checked: it plays
// MeasureHands hands at a table of its own against house bots, with its
// memory held to MeasureLimit, and the most wasm memory it used is its
// peak, from which its sessions reserve its memory. The limit keeps the check small
// beside the server that runs it; a bot that needs more is not measured,
// and a session reserves the whole seat limit for it.
const (
	MeasureHands = 200
	MeasureLimit = 512 << 20
	measureSeed  = 1
)

// Measure plays the bot p, with its data in dataDir ("" for none), at
// chair 0 of a table of MeasureHands hands, with house filling the other
// chairs in turn (each started afresh; a defender that faults or busts is
// replaced the same way, and closed as it stands up), under a ring seat's
// limits but for its memory, held to MeasureLimit. It returns the bot's
// peak memory, or, as why, the reason it has none: it faulted (out of the
// limit's memory, or anything else, which leaves its peak a lower bound).
// A bot whose constructor returned an error (with its data there) is a
// *Refused error: it says it cannot play. A fault (out of memory, a trap,
// ...) is never a refusal: it is a reason the bot has no measurement. A
// bot that catches a failed allocation under MeasureLimit and returns it
// as an error is refused too, with that error as the reason. Any other err is
// the measurement's own failure: no house bot, the data or a house bot
// that would not load.
func Measure(p *arena.Program, dataDir string, house []*Module) (peak uint64, why string, err error) {
	if len(house) == 0 {
		return 0, "", fmt.Errorf("session: no house bots to measure against")
	}
	var data arena.Files
	if dataDir != "" {
		if data, err = dataFiles(dataDir); err != nil {
			return 0, "", fmt.Errorf("session: the data to measure with: %w", err)
		}
	}
	bot, err := SeatWithin(p, data, MeasureLimit)
	if err != nil {
		return 0, "", err
	}
	if f := bot.Report().Fault; f != nil && f.Kind == arena.FaultStart {
		bot.Close()
		return 0, "", &Refused{Reason: f.Detail}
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
			return 0, "", fmt.Errorf("session: a house bot to measure against: %w", err)
		}
		players = append(players, b)
	}
	_, err = Play(Config{Seed: measureSeed, Players: players, Challenger: 0, HandCap: MeasureHands,
		ReplaceBusted: true, Replace: func(int) (sdk.Bot, error) { return defender() }, Retire: retire})
	if err != nil {
		return 0, "", fmt.Errorf("session: the table to measure at: %w", err)
	}
	r := bot.Report()
	switch {
	case r.Fault != nil && r.Fault.Kind == arena.FaultMemory:
		return 0, fmt.Sprintf("it needs more than the %d MiB a check gives it", MeasureLimit>>20), nil
	case r.Fault != nil:
		return 0, fmt.Sprintf("it stopped in the check (%s: %s)", r.Fault.Kind, r.Fault.Detail), nil
	}
	return r.MemoryBytes, "", nil
}

// Refused is Measure's answer for a bot that said it cannot play: its
// constructor returned Reason as an error when it started.
type Refused struct{ Reason string }

func (r *Refused) Error() string { return "it would not start: " + r.Reason }

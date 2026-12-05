package session

import (
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// pilot1Fuel is the most fuel a pilot1 decision may take: the ring seats'
// per-decision budget.
const pilot1Fuel = 100_000_000

// fuelMeter records the fuel of each decision a wasm bot makes.
type fuelMeter struct {
	*arena.Bot
	fuel []uint64
}

func (m *fuelMeter) Act(s sdk.State) sdk.Action {
	before := m.Report().Fuel
	a := m.Bot.Act(s)
	m.fuel = append(m.fuel, m.Report().Fuel-before)
	return a
}

// pilot1Data is the directory with pilot1.bin, which is kept outside the
// repository: OBGL_PILOT1_DATA.
func pilot1Data(t *testing.T) string {
	dir := os.Getenv("OBGL_PILOT1_DATA")
	if dir == "" {
		t.Skip("OBGL_PILOT1_DATA not set (the directory with pilot1.bin)")
	}
	return dir
}

// pilot1Seat loads pilot1 with a budget of pilot1Fuel a decision, banked.
func pilot1Seat(t *testing.T) *fuelMeter {
	t.Helper()
	limits := Limits()
	limits.FuelPerDecision = pilot1Fuel
	b, err := program(t, "pilot1").Start(arena.Config{Data: os.DirFS(pilot1Data(t)), Ring: true, Limits: limits})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { b.Close() })
	if r := b.Report(); r.Fault != nil {
		t.Fatalf("load: %v", r.Fault)
	}
	return &fuelMeter{Bot: b}
}

// Two pilot1 seats play 200 hands with the four animals under the ring
// budget: every seat plays every decision itself, nobody faults, and no
// pilot1 decision takes more than pilot1Fuel.
func TestPilot1Table(t *testing.T) {
	meters := []*fuelMeter{pilot1Seat(t), pilot1Seat(t)}
	ps := []sdk.Bot{meters[0], meters[1]}
	ps = append(ps, animalSeats(t, animals...)...)
	res, err := Play(Config{Seed: 5, Players: ps, HandCap: 200})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 200 || res.Stopped != "cap" || len(res.Entries) != 6 {
		t.Fatalf("%d hands (%s), %d entries", res.Hands, res.Stopped, len(res.Entries))
	}
	for _, e := range res.Entries {
		var r arena.Report
		if m, ok := e.Player.(*fuelMeter); ok {
			r = m.Report()
		} else {
			r = e.Player.(*arena.Bot).Report()
		}
		if r.Fault != nil || r.Decisions == 0 || r.Played != r.Decisions || r.Illegal != 0 || r.Errors != 0 {
			t.Fatalf("chair %d: %d decisions, %d played, %d illegal, first error %q, fault %v",
				e.Chair, r.Decisions, r.Played, r.Illegal, r.FirstError, r.Fault)
		}
	}
	netsAddUp(t, res)
	var all []uint64
	for i, m := range meters {
		r := m.Report()
		if len(m.fuel) != r.Decisions {
			t.Fatalf("pilot1 %d: %d measured, %d decisions", i, len(m.fuel), r.Decisions)
		}
		t.Logf("pilot1 %d: load fuel %d (%v), %d decisions", i, r.StartFuel, r.StartTime, r.Decisions)
		all = append(all, m.fuel...)
	}
	slices.Sort(all)
	q := func(p float64) uint64 { return all[int(p*float64(len(all)-1))] }
	t.Logf("fuel per decision over %d: p50 %d, p99 %d, max %d", len(all), q(0.5), q(0.99), all[len(all)-1])
	if top := all[len(all)-1]; top > pilot1Fuel {
		t.Fatalf("a pilot1 decision took %d fuel, over %d", top, pilot1Fuel)
	}
}

// At a seven-chair table pilot1 exits at its first decision, which ends
// the table it challenges, rather than play a state it misreads.
func TestPilot1RefusesSevenChairs(t *testing.T) {
	p := pilot1Seat(t)
	ps := []sdk.Bot{p}
	ps = append(ps, animalSeats(t, append(animals, "badger", "jaguar")...)...)
	res, err := Play(Config{Seed: 5, Players: ps, HandCap: 20})
	if err != nil {
		t.Fatal(err)
	}
	r := p.Report()
	if res.Stopped != "fault" || r.Fault == nil || r.Fault.Kind != arena.FaultExit || r.Fault.Decision != 1 ||
		!strings.Contains(string(r.Output), "at most 6 chairs, not 7") {
		t.Fatalf("stopped %s, fault %v, output %q", res.Stopped, r.Fault, r.Output)
	}
}

package session

import (
	"os"
	"slices"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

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

// The neural player at a table with the four animals: it loads its
// weights, plays every decision itself, and the test reports its fuel per
// decision. Its weights live outside the repository: set
// OBGL_PILOT1_DATA to the directory that holds pilot1.bin.
func TestPilot1Table(t *testing.T) {
	dir := os.Getenv("OBGL_PILOT1_DATA")
	if dir == "" {
		t.Skip("OBGL_PILOT1_DATA not set (the directory with pilot1.bin)")
	}
	limits := Limits()
	limits.FuelPerDecision = 1_000_000_000 // measuring, not limiting
	var ps []sdk.Bot
	var meters []*fuelMeter
	for range 2 {
		b, err := program(t, "pilot1").Start(arena.Config{Data: os.DirFS(dir), Ring: true, Limits: limits})
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { b.Close() })
		if r := b.Report(); r.Fault != nil {
			t.Fatalf("load: %v", r.Fault)
		}
		m := &fuelMeter{Bot: b}
		meters = append(meters, m)
		ps = append(ps, m)
	}
	for _, a := range animals[:4] {
		b, err := Seat(program(t, "tgen"), os.DirFS("../guests/tgen/animals/"+a))
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { b.Close() })
		ps = append(ps, b)
	}
	res, err := Play(Config{Seed: 5, Players: ps, HandCap: 200})
	if err != nil {
		t.Fatal(err)
	}
	if res.Stopped != "cap" {
		t.Fatalf("stopped: %s", res.Stopped)
	}
	var all []uint64
	for i, m := range meters {
		r := m.Report()
		if r.Fault != nil || r.Played != r.Decisions || r.Illegal != 0 || r.Errors != 0 {
			t.Fatalf("pilot1 %d: %d decisions, %d played, %d illegal, first error %q, fault %v",
				i, r.Decisions, r.Played, r.Illegal, r.FirstError, r.Fault)
		}
		t.Logf("pilot1 %d: load fuel %d (%v), %d decisions", i, r.StartFuel, r.StartTime, r.Decisions)
		all = append(all, m.fuel...)
	}
	slices.Sort(all)
	q := func(p float64) uint64 { return all[int(p*float64(len(all)-1))] }
	t.Logf("fuel per decision over %d: p50 %d, p99 %d, max %d", len(all), q(0.5), q(0.99), all[len(all)-1])
}

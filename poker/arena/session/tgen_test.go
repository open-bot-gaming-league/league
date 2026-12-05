package session

import (
	"os"
	"slices"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

var animals = []string{"badger", "anglerfish", "jaguar", "cheetah"}

// animalTable seats the four rules-engine animals (one module, four data
// directories) with a Dove and a Shark, and plays it.
func animalTable(t *testing.T, seed uint64) Result {
	t.Helper()
	var ps []sdk.Bot
	for _, a := range animals {
		b, err := Seat(program(t, "tgen"), os.DirFS("../guests/tgen/animals/"+a))
		if err != nil {
			t.Fatalf("%s: %v", a, err)
		}
		t.Cleanup(func() { b.Close() })
		ps = append(ps, b)
	}
	ps = append(ps, seats(t, "dove", "shark")...)
	res, err := Play(Config{Seed: seed, Players: ps, HandCap: 300})
	if err != nil {
		t.Fatal(err)
	}
	return res
}

// The animals play every decision themselves, legally, without a fault,
// and a seed replays the table exactly.
func TestAnimalTable(t *testing.T) {
	res := animalTable(t, 21)
	if res.Hands != 300 || res.Stopped != "cap" || len(res.Entries) != 6 {
		t.Fatalf("%d hands (%s), %d entries", res.Hands, res.Stopped, len(res.Entries))
	}
	var nets []int
	for i, e := range res.Entries {
		r := e.Player.(*arena.Bot).Report()
		if r.Fault != nil || r.Decisions == 0 || r.Played != r.Decisions || r.Illegal != 0 || r.Errors != 0 {
			t.Fatalf("chair %d: %d decisions, %d played, %d illegal, first error %q, fault %v",
				e.Chair, r.Decisions, r.Played, r.Illegal, r.FirstError, r.Fault)
		}
		if i < len(animals) {
			t.Logf("%s: %d decisions, max fuel per decision %d, load fuel %d", animals[i], r.Decisions, r.MaxDecisionFuel, r.StartFuel)
		}
		nets = append(nets, e.Net)
	}
	netsAddUp(t, res)
	var again []int
	for _, e := range animalTable(t, 21).Entries {
		again = append(again, e.Net)
	}
	if !slices.Equal(nets, again) {
		t.Fatalf("the same seed played two tables: nets %v then %v", nets, again)
	}
}

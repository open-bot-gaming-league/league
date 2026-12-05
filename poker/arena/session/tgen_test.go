package session

import (
	"os"
	"reflect"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

var animals = []string{"badger", "anglerfish", "jaguar", "cheetah"}

// animalSeats loads a rules-engine animal (one module, a data directory
// each) for each name; the test closes them.
func animalSeats(t *testing.T, names ...string) []sdk.Bot {
	t.Helper()
	var ps []sdk.Bot
	for _, a := range names {
		b, err := Seat(program(t, "tgen"), os.DirFS("../guests/tgen/animals/"+a))
		if err != nil {
			t.Fatalf("%s: %v", a, err)
		}
		t.Cleanup(func() { b.Close() })
		ps = append(ps, b)
	}
	return ps
}

// animalTable plays six animals (the four, then a second Badger and
// Jaguar) for 300 hands, checks every seat played every decision itself,
// legally and without a fault, and returns the hands.
func animalTable(t *testing.T, seed uint64) (Result, []HandRecord) {
	t.Helper()
	names := append(append([]string{}, animals...), "badger", "jaguar")
	var hands []HandRecord
	res, err := Play(Config{Seed: seed, Players: animalSeats(t, names...), HandCap: 300,
		OnHand: func(h HandRecord) { hands = append(hands, h) }})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 300 || res.Stopped != "cap" || len(res.Entries) != 6 || len(hands) != 300 {
		t.Fatalf("%d hands (%s), %d entries, %d records", res.Hands, res.Stopped, len(res.Entries), len(hands))
	}
	for i, e := range res.Entries {
		r := e.Player.(*arena.Bot).Report()
		if r.Fault != nil || r.Decisions == 0 || r.Played != r.Decisions || r.Illegal != 0 || r.Errors != 0 {
			t.Fatalf("chair %d (%s): %d decisions, %d played, %d illegal, first error %q, fault %v",
				e.Chair, names[i], r.Decisions, r.Played, r.Illegal, r.FirstError, r.Fault)
		}
		t.Logf("%s: %d decisions, max fuel per decision %d, load fuel %d", names[i], r.Decisions, r.MaxDecisionFuel, r.StartFuel)
	}
	netsAddUp(t, res)
	return res, hands
}

// The animals play every decision themselves, legally, without a fault,
// and a seed replays the table exactly: every hand's cards, moves and
// results, and every seat's final account.
func TestAnimalTable(t *testing.T) {
	res, hands := animalTable(t, 21)
	res2, hands2 := animalTable(t, 21)
	for k := range hands {
		if !reflect.DeepEqual(hands[k], hands2[k]) {
			t.Fatalf("the same seed played hand %d two ways:\n%+v\n%+v", hands[k].Hand, *hands[k].Ring, *hands2[k].Ring)
		}
	}
	for i := range res.Entries {
		a, b := res.Entries[i], res2.Entries[i]
		a.Player, b.Player = nil, nil
		if !reflect.DeepEqual(a, b) {
			t.Fatalf("chair %d: %+v then %+v", i, a, b)
		}
	}
}

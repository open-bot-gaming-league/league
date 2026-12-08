package main

import (
	"encoding/json"
	"os"
	"reflect"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots/stickleback"
)

func TestBundledGenomeCoversPolicy(t *testing.T) {
	data, err := os.ReadFile("genome.json")
	if err != nil {
		t.Fatal(err)
	}
	var values map[string]*float64
	if err := json.Unmarshal(data, &values); err != nil {
		t.Fatal(err)
	}
	typ := reflect.TypeOf(stickleback.Genome{})
	if len(values) != typ.NumField() {
		t.Fatalf("genome has %d settings, policy expects %d", len(values), typ.NumField())
	}
	for i := range typ.NumField() {
		name := typ.Field(i).Name
		if values[name] == nil {
			t.Errorf("genome missing a numeric %s", name)
		}
	}
}

func TestBundledGenomeActsPreflop(t *testing.T) {
	data, err := os.ReadFile("genome.json")
	if err != nil {
		t.Fatal(err)
	}
	var g stickleback.Genome
	if err := json.Unmarshal(data, &g); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name string
		hole [2]sdk.Card
		want sdk.Action
	}{
		{"opens aces", [2]sdk.Card{48, 49}, sdk.Action{Kind: sdk.Raise, To: 239}},
		{"folds seven-deuce offsuit", [2]sdk.Card{20, 1}, sdk.Action{Kind: sdk.Fold}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := sdk.State{
				Hand: 1, Seat: 3, Button: 0, Round: sdk.Preflop, Hole: tc.hole,
				Pot: 150, Stack: 20000, BigBlind: 100,
				Seats: []sdk.SeatState{{Stack: 20000}, {Stack: 19950, InRound: 50}, {Stack: 19900, InRound: 100}, {Stack: 20000}, {Stack: 20000}, {Stack: 20000}},
				Legal: sdk.Legal{Fold: true, Call: 100, MinTo: 200, MaxTo: 20000},
			}
			got := stickleback.New(g).Act(s)
			if got != tc.want || !s.Legal.Allows(got) {
				t.Fatalf("got %v, want legal %v", got, tc.want)
			}
		})
	}
}

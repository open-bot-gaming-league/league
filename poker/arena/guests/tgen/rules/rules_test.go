package rules

import (
	"math/rand/v2"
	"reflect"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func cards(t *testing.T, s string) []sdk.Card {
	t.Helper()
	var out []sdk.Card
	for _, f := range strings.Fields(s) {
		c, err := sdk.ParseCard(f)
		if err != nil {
			t.Fatal(err)
		}
		out = append(out, c)
	}
	return out
}

func TestStrengthCountsEveryFiveCardHand(t *testing.T) {
	var n [9]int
	var cs [5]sdk.Card
	for a := range sdk.Card(52) {
		for b := a + 1; b < 52; b++ {
			for c := b + 1; c < 52; c++ {
				for d := c + 1; d < 52; d++ {
					for e := d + 1; e < 52; e++ {
						cs = [5]sdk.Card{a, b, c, d, e}
						n[category(strength(cs[:]))]++
					}
				}
			}
		}
	}
	want := [9]int{1302540, 1098240, 123552, 54912, 10200, 5108, 3744, 624, 40}
	if n != want {
		t.Fatalf("category counts %v, want %v", n, want)
	}
}

// Two hands on one board compare the same way here as in the engine.
func TestStrengthOrdersLikeTheEngine(t *testing.T) {
	rng := rand.New(rand.NewPCG(3, 4))
	sign := func(a, b uint32) int {
		switch {
		case a > b:
			return 1
		case a < b:
			return -1
		}
		return 0
	}
	for range 200000 {
		p := rng.Perm(52)
		var c [9]sdk.Card
		for i := range c {
			c[i] = sdk.Card(p[i])
		}
		board := c[4:9]
		mine := sign(strength(append([]sdk.Card{c[0], c[1]}, board...)), strength(append([]sdk.Card{c[2], c[3]}, board...)))
		eng := sign(sdk.Strength(c[0:2], board), sdk.Strength(c[2:4], board))
		if mine != eng {
			t.Fatalf("%v %v on %v: %d here, %d in the engine", c[0:2], c[2:4], board, mine, eng)
		}
	}
}

func TestHandLevel(t *testing.T) {
	for _, tc := range []struct {
		hole, board string
		level       int
		draw        bool
	}{
		{"As Ks", "Ah 7d 2c", levelTopPair, false},
		{"Qs Qd", "Jh 7d 2c", levelOverpair, false},
		{"7s 7h", "7d Kc 2h", levelSet, false},
		{"8s 9s", "7s 2s Kd", levelNothing, true},        // four to a flush
		{"8c 9d", "7s 6h Kd", levelNothing, true},        // open-ended
		{"8c 9d", "7s 6h Kd 2c Ac", levelNothing, false}, // the river: no draws
		{"Ac 2d", "Ks Kh 7d", levelBoardPair, false},
		{"3c 2d", "5s 5h 5d 5c Qh", levelNothing, false},  // the board plays
		{"Ac Kd", "5s 5h 5d 5c Qh", levelStraight, false}, // the ace kicker counts: quads, a straight or better
		{"7c 3d", "Ks 7h 2d", levelWeakPair, false},
		{"Kc 7d", "Ks 7h 2d", levelOverpair, false}, // two pair with both hole cards
		{"6c 5d", "7s 8h 9d", levelStraight, false},
	} {
		h := cards(t, tc.hole)
		l, d := handLevel([2]sdk.Card{h[0], h[1]}, cards(t, tc.board))
		if l != tc.level || d != tc.draw {
			t.Errorf("%s on %s: level %d draw %v, want %d %v", tc.hole, tc.board, l, d, tc.level, tc.draw)
		}
	}
}

// A six-seat State: the button is chair 4; chair 0 (the big blind) faces
// an all-in from chair 2 and a call from chair 3; chair 1 folded; chair 5
// is empty this hand.
func ringState(t *testing.T) sdk.State {
	h := cards(t, "Ah Ad")
	return sdk.State{
		Hand: 7, Seat: 0, Button: 4, Round: sdk.Preflop, Hole: [2]sdk.Card{h[0], h[1]},
		Pot: 50 + 100 + 1500 + 1500, Stack: 4900, InRound: 100,
		Seats: []sdk.SeatState{
			{Stack: 4900, InRound: 100}, {Stack: 3000, Folded: true}, {Stack: 0, InRound: 1500},
			{Stack: 8500, InRound: 1500}, {Stack: 950, InRound: 50, Folded: true}, {Folded: true},
		},
		Legal: sdk.Legal{Fold: true, Call: 1400, MinTo: 2900, MaxTo: 5000},
		History: []sdk.Event{
			{Seat: 1, Round: sdk.Preflop, Kind: sdk.Fold},
			{Seat: 2, Round: sdk.Preflop, Kind: sdk.Raise, To: 1500, Cost: 1500},
			{Seat: 3, Round: sdk.Preflop, Kind: sdk.Call, To: 1500, Cost: 1500},
			{Seat: 4, Round: sdk.Preflop, Kind: sdk.Fold},
		},
		BigBlind: 100,
	}
}

func TestViewOfARing(t *testing.T) {
	v := viewOf(ringState(t))
	want := view{pot: 3150, stack: 4900, toCall: 1400, bet: 100, bb: 100, round: sdk.Preflop,
		dealt: 5, live: 3, toButton: 4, raises: 1, effStack: 5000, facingAll: true}
	v.hole, v.board = [2]sdk.Card{}, nil
	if !reflect.DeepEqual(v, want) {
		t.Fatalf("view\n%+v\nwant\n%+v", v, want)
	}
}

func testConfig() Config {
	return Config{PreflopTightness: 0.5, Aggression: 0.5, BluffFrequency: 0.1, PositionAware: true, StackAware: true,
		ThreeBetFrequency: 0.05, ShoveThresholdBB: 10,
		Streets: map[string]Street{"flop": {0.66, 0.6}, "turn": {0.75, 0.4}, "river": {0.8, 0.3}},
		AllIn:   &AllInCall{PreT0: 0.8, PreK: 0.05, PostE0: 0.4, PostK: 0.1}}
}

func TestAcesCallTheAllIn(t *testing.T) {
	b, err := New(testConfig())
	if err != nil {
		t.Fatal(err)
	}
	if a := b.Decide(ringState(t), rand.New(rand.NewPCG(1, 1))); a != (sdk.Action{Kind: sdk.Call}) {
		t.Fatalf("aces facing an all-in: %v, want call", a)
	}
	s := ringState(t)
	h := cards(t, "7c 2d")
	s.Hole = [2]sdk.Card{h[0], h[1]}
	if a := b.Decide(s, rand.New(rand.NewPCG(1, 1))); a != (sdk.Action{Kind: sdk.Fold}) {
		t.Fatalf("seven-deuce facing an all-in: %v, want fold", a)
	}
}

func TestParseConfig(t *testing.T) {
	good := `{"PreflopTightness":0.5,"Aggression":0.5,"BluffFrequency":0.1,"PositionAware":true,"StackAware":true,
		"TrapMode":false,"ThreeBetFrequency":0.05,"ShoveThresholdBB":10,
		"Streets":{"flop":{"BetSize":0.66,"CbetFrequency":0.6},"turn":{"BetSize":0.75,"CbetFrequency":0.4},"river":{"BetSize":0.8,"CbetFrequency":0.3}}}`
	if _, err := ParseConfig([]byte(good)); err != nil {
		t.Fatal(err)
	}
	for name, bad := range map[string]string{
		"unknown field": strings.Replace(good, "TrapMode", "SlowPlay", 1),
		"rate above 1":  strings.Replace(good, `"Aggression":0.5`, `"Aggression":1.5`, 1),
		"no river":      strings.Replace(good, `,"river":{"BetSize":0.8,"CbetFrequency":0.3}`, "", 1),
		"two values":    good + good,
		"stray ]":       good + "]",
		"stray }":       good + "}",
		"trailing junk": good + " x",
	} {
		if _, err := ParseConfig([]byte(bad)); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

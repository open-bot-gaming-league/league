package nn

import (
	"crypto/sha256"
	"encoding/hex"
	"math"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func TestPositions(t *testing.T) {
	for _, tc := range []struct {
		button int
		dealt  []int
		want   string
	}{
		{0, []int{0, 1, 2, 3, 4, 5}, "0BTN 1SB 2BB 3UTG 4HJ 5CO"},
		{3, []int{0, 1, 2, 3, 4, 5}, "0UTG 1HJ 2CO 3BTN 4SB 5BB"},
		{0, []int{0, 2, 4}, "0BTN 2SB 4BB"},
		{2, []int{0, 2}, "0BB 2BTN"},              // heads-up: the button is the small blind
		{1, []int{0, 2, 3, 4}, "0CO 2SB 3BB 4HJ"}, // a dead button: nobody on it
	} {
		p := positions(tc.button, tc.dealt)
		var got []string
		for _, j := range tc.dealt {
			if name, ok := p[j]; ok {
				got = append(got, string(rune('0'+j))+name)
			}
		}
		if g := strings.Join(got, " "); g != tc.want {
			t.Errorf("button %d dealt %v: %s, want %s", tc.button, tc.dealt, g, tc.want)
		}
	}
}

// Six seats on the flop, button 5: chair 0 (the small blind) bet, chair 2
// called, the rest folded preflop after the big blind's check.
func flopState(t *testing.T) sdk.State {
	c := func(s string) sdk.Card {
		x, err := sdk.ParseCard(s)
		if err != nil {
			t.Fatal(err)
		}
		return x
	}
	return sdk.State{
		Hand: 3, Seat: 2, Button: 5, Round: sdk.Flop,
		Hole:  [2]sdk.Card{c("Ah"), c("Kh")},
		Board: []sdk.Card{c("2h"), c("7h"), c("Qd")},
		Pot:   100*3 + 150, Stack: 9900, InRound: 0,
		Seats: []sdk.SeatState{
			{Stack: 9750, InRound: 150}, {Stack: 9900}, {Stack: 9900},
			{Stack: 10000, Folded: true}, {Stack: 10000, Folded: true}, {Stack: 10000, Folded: true},
		},
		Legal: sdk.Legal{Fold: true, Call: 150, MinTo: 300, MaxTo: 9900},
		History: []sdk.Event{
			{Seat: 2, Round: sdk.Preflop, Kind: sdk.Call, To: 100, Cost: 100},
			{Seat: 3, Round: sdk.Preflop, Kind: sdk.Fold},
			{Seat: 4, Round: sdk.Preflop, Kind: sdk.Fold},
			{Seat: 5, Round: sdk.Preflop, Kind: sdk.Fold},
			{Seat: 0, Round: sdk.Preflop, Kind: sdk.Call, To: 100, Cost: 50},
			{Seat: 1, Round: sdk.Preflop, Kind: sdk.Check, To: 100},
			{Seat: 0, Round: sdk.Flop, Kind: sdk.Raise, To: 150, Cost: 150},
			{Seat: 1, Round: sdk.Flop, Kind: sdk.Fold},
		},
		BigBlind: 100,
	}
}

func TestReadRebuildsTheHand(t *testing.T) {
	tb := read(flopState(t))
	if want := []int{250, 100, 100, 0, 0, 0}; !equalInts(tb.committed, want) {
		t.Fatalf("committed %v, want %v", tb.committed, want)
	}
	if len(tb.moves) != 8 || tb.moves[6].pot != 450 || tb.moves[6].stack != 9750 || tb.moves[6].kind != kRaise {
		t.Fatalf("moves %+v", tb.moves)
	}
	if tb.curBet != 150 || tb.minInc != 150 || !tb.fullRaise() {
		t.Fatalf("bet %d, min raise %d, full %v", tb.curBet, tb.minInc, tb.fullRaise())
	}
	var o Obs
	m := Encode(flopState(t), &o)
	if !m.Has(aFold) || !m.Has(aCall) || !m.Has(aAllIn) || m.Has(aOpen0) || !m.Has(aFrac0) {
		t.Fatalf("mask %013b", m)
	}
	ones := map[int]bool{}
	for _, i := range o.Ones[:o.N] {
		ones[int(i)] = true
	}
	for name, i := range map[string]int{"hero dealt": bSeats, "hero UTG": bSeats + 4 + 3, "flop": bStreet + 1,
		"flush draw made: high card": bMade + 0, "last aggressor two chairs on": bSeats + 4*seatB + 3,
		"AKs": bClass + classIndex(flopState(t).Hole[0], flopState(t).Hole[1])} {
		if !ones[i] {
			t.Errorf("%s (%d) not set", name, i)
		}
	}
	if got := o.Reals[rPot+1]; got != float32(150)/100/100 {
		t.Errorf("to call %v", got)
	}
}

func equalInts(a, b []int) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func TestPickFollowsTheDraw(t *testing.T) {
	var l [NActions]float32
	l[aFold], l[aCall] = 0, float32(math.Log(3)) // fold 1/4, call 3/4
	m := Mask(1<<aFold | 1<<aCall)
	if pick(&l, m, 0.24) != aFold || pick(&l, m, 0.26) != aCall || pick(&l, Mask(1<<aCall), 0.01) != aCall {
		t.Fatal("pick does not follow u through the legal entries")
	}
}

func TestLoadRefusesOtherBytes(t *testing.T) {
	data := make([]byte, Size)
	copy(data, WeightsMagic)
	sum := sha256.Sum256(data)
	good := hex.EncodeToString(sum[:])
	if _, err := Load(data, good); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(data[:Size-4], good); err == nil {
		t.Error("short weights loaded")
	}
	data[100] = 1
	if _, err := Load(data, good); err == nil {
		t.Error("weights with another sha256 loaded")
	}
}

// With every weight zero but the output bias, the logits are the bias.
func TestLogitsOfAZeroNet(t *testing.T) {
	data := make([]byte, Size)
	copy(data, WeightsMagic)
	sum := sha256.Sum256(data)
	n, err := Load(data, hex.EncodeToString(sum[:]))
	if err != nil {
		t.Fatal(err)
	}
	for i := range n.outB {
		n.outB[i] = float32(i)
	}
	var o Obs
	Encode(flopState(t), &o)
	var out [NActions]float32
	n.Logits(&o, &out)
	for i, v := range out {
		if v != float32(i) {
			t.Fatalf("logit %d = %v", i, v)
		}
	}
	if g := gelu(1); math.Abs(g-0.8413447460685429) > 1e-15 {
		t.Fatalf("gelu(1) = %v", g)
	}
}

// shortBlinds is a live flop where both blinds went all in posting:
// chair 0 the small blind with sb chips, chair 1 the big blind with bb,
// chairs 2 and 3 called, 4 and 5 folded.
func shortBlinds(t *testing.T, sb, bb int) sdk.State {
	t.Helper()
	cards := make([]engine.Card, engine.RingCards(6))
	for i := range cards {
		cards[i] = engine.Card(i)
	}
	h, err := engine.NewRingHand([]int{sb, bb, 1000, 1000, 1000, 1000}, 5, 50, 100, cards)
	if err != nil {
		t.Fatal(err)
	}
	for _, k := range []sdk.Kind{sdk.Call, sdk.Call, sdk.Fold, sdk.Fold} {
		if err := sdk.PlayRing(h, sdk.Action{Kind: k}); err != nil {
			t.Fatal(err)
		}
	}
	s := sdk.RingState(h, 1, h.ToAct(), 100, nil)
	if s.Round != sdk.Flop || s.Seat != 2 {
		t.Fatalf("round %v, chair %d to act", s.Round, s.Seat)
	}
	return s
}

// After the preflop the State cannot tell 20/60 from 30/50 in the blinds:
// both get the same estimate, which keeps every chip and keeps each blind
// within its size.
func TestShortBlindsEstimate(t *testing.T) {
	for _, c := range [][2]int{{20, 60}, {30, 50}, {50, 30}, {10, 10}, {1, 1}, {1, 99}, {49, 1}, {50, 100}} {
		tb := read(shortBlinds(t, c[0], c[1]))
		sum := 0
		for _, x := range tb.committed {
			sum += x
		}
		sb, bb := tb.committed[0], tb.committed[1]
		if sum != tb.s.Pot || sb < 1 || sb > 50 || bb < 1 || bb > 100 || sb+bb != c[0]+c[1] {
			t.Errorf("blinds %v: committed %v (pot %d)", c, tb.committed, tb.s.Pot)
		}
	}
	a, b := read(shortBlinds(t, 20, 60)), read(shortBlinds(t, 30, 50))
	if a.committed[0] != 26 || a.committed[1] != 54 || !equalInts(a.committed, b.committed) {
		t.Errorf("20/60 gives %v, 30/50 gives %v: want 26/54 for both", a.committed, b.committed)
	}
}

func TestMoreThanSixChairsPanics(t *testing.T) {
	s := flopState(t)
	s.Seats = append(s.Seats, sdk.SeatState{Folded: true})
	defer func() {
		if recover() == nil {
			t.Fatal("a seven-chair State encoded")
		}
	}()
	var o Obs
	Encode(s, &o)
}

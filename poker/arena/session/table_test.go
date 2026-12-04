package session

import (
	"reflect"
	"testing"
)

func six(p Player) []Player { return []Player{p, p, p, p, p, p} }

type recorder struct{ hands []HandRecord }

func (r *recorder) on(h HandRecord) { h.Ring = nil; r.hands = append(r.hands, h) }

// The same seed plays the same table, and a longer run's first hands are
// the shorter run's hands exactly: the result is a prefix of the deal order,
// so where a table is cut off changes only how many hands it played.
func TestPrefixDeterminism(t *testing.T) {
	var a, b, c recorder
	ra, err := Play(Config{Seed: 42, Players: six(Random{}), HandCap: 300, OnHand: a.on})
	if err != nil {
		t.Fatal(err)
	}
	rb, _ := Play(Config{Seed: 42, Players: six(Random{}), HandCap: 300, OnHand: b.on})
	if !reflect.DeepEqual(ra, rb) || !reflect.DeepEqual(a.hands, b.hands) {
		t.Fatal("the same seed and hand count played two different tables")
	}
	if _, err := Play(Config{Seed: 42, Players: six(Random{}), HandCap: 600, OnHand: c.on}); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(c.hands[:300], a.hands) {
		t.Fatal("600 hands do not start with the 300-hand table")
	}
	var d recorder
	Play(Config{Seed: 43, Players: six(Random{}), HandCap: 300, OnHand: d.on})
	if reflect.DeepEqual(d.hands, a.hands) {
		t.Fatal("another seed played the same table")
	}
}

// Chips are conserved across hands and rebuys: every seat's net adds up to
// zero, a seat is topped back to 200 bb only at zero, and a rebuy happens.
func TestRebuyInPlace(t *testing.T) {
	var rec recorder
	res, err := Play(Config{Seed: 7, Players: six(Random{}), HandCap: 2000, OnHand: rec.on})
	if err != nil {
		t.Fatal(err)
	}
	sum, rebuys := 0, 0
	for i := range res.Net {
		sum += res.Net[i]
		rebuys += res.Rebuys[i]
		if res.Bought[i] != BuyIn*(1+res.Rebuys[i]) {
			t.Fatalf("seat %d bought %d with %d rebuys", i, res.Bought[i], res.Rebuys[i])
		}
	}
	if sum != 0 {
		t.Fatalf("nets add up to %d, not 0", sum)
	}
	if rebuys == 0 {
		t.Fatal("no seat went bust in 2,000 hands of Random: the test covers no rebuy")
	}
	// A seat that ended a hand with chips starts the next with the same chips.
	for k := 1; k < len(rec.hands); k++ {
		for i, s := range rec.hands[k-1].Stacks {
			start := rec.hands[k].Stacks[i] - rec.hands[k].Net[i]
			if (s > 0 && start != s) || (s == 0 && start != BuyIn) {
				t.Fatalf("hand %d seat %d: ended %d, next started %d", k+1, i, s, start)
			}
		}
	}
}

// Stop is asked only between hands: never before hand 1, once before every
// later hand, and the table stops exactly where it first says yes.
func TestCutoffAtHandBoundary(t *testing.T) {
	var asked []int
	res, err := Play(Config{Seed: 1, Players: six(Random{}), HandCap: 1000,
		Stop: func(played int) bool { asked = append(asked, played); return played >= 37 }})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 37 || res.Stopped != "stop" {
		t.Fatalf("stopped after %d hands (%s), want 37 (stop)", res.Hands, res.Stopped)
	}
	for i, p := range asked {
		if p != i+1 {
			t.Fatalf("Stop was asked %v: want 1, 2, ..., 37", asked)
		}
	}
	res, _ = Play(Config{Seed: 1, Players: six(Random{}), HandCap: 37})
	if res.Hands != 37 || res.Stopped != "cap" {
		t.Fatalf("hand cap 37: %d hands (%s)", res.Hands, res.Stopped)
	}
}

func TestButtonRotates(t *testing.T) {
	var rec recorder
	Play(Config{Seed: 9, Players: six(Caller{}), HandCap: 13, OnHand: rec.on})
	for k := 1; k < len(rec.hands); k++ {
		if rec.hands[k].Button != (rec.hands[k-1].Button+1)%6 {
			t.Fatalf("button %d then %d", rec.hands[k-1].Button, rec.hands[k].Button)
		}
	}
}

func TestDeckDependsOnlyOnSeedAndHand(t *testing.T) {
	if !reflect.DeepEqual(Deck(5, 17, 6), Deck(5, 17, 6)) || reflect.DeepEqual(Deck(5, 17, 6), Deck(5, 18, 6)) {
		t.Fatal("hand 17's deck is not a function of the seed and the hand number")
	}
}

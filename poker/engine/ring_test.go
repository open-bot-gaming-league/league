package engine

import (
	"math/rand/v2"
	"strings"
	"testing"
)

// ringCards parses "seat0 seat0 seat1 seat1 ... board x5" card names.
func ringCards(t *testing.T, s string) []Card {
	t.Helper()
	var cs []Card
	for _, f := range strings.Fields(s) {
		c, err := ParseCard(f)
		if err != nil {
			t.Fatal(err)
		}
		cs = append(cs, c)
	}
	return cs
}

func newRing(t *testing.T, stacks []int, button, sb, bb int, cards string) *RingHand {
	t.Helper()
	h, err := NewRingHand(stacks, button, sb, bb, ringCards(t, cards))
	if err != nil {
		t.Fatal(err)
	}
	return h
}

func play(t *testing.T, h *RingHand, seat int, kind ActionKind, to int) {
	t.Helper()
	if h.ToAct() != seat {
		t.Fatalf("seat %d to act, want %d", h.ToAct(), seat)
	}
	if err := h.Play(kind, to); err != nil {
		t.Fatalf("seat %d: %v", seat, err)
	}
}

func stacks(h *RingHand) []int {
	var s []int
	for _, x := range h.Seats {
		s = append(s, x.Stack)
	}
	return s
}

func eq(a, b []int) bool {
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

// Six seats, button 0: seat 1 posts 50, seat 2 posts 100, seat 3 acts first
// facing 100 with a full raise to 200 the smallest wager.
const six = "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac Ad Ah As Kc"

func TestRingBlindsAndFirstActor(t *testing.T) {
	h := newRing(t, []int{20000, 20000, 20000, 20000, 20000, 20000}, 0, 50, 100, six)
	if h.Seats[1].Put != 50 || h.Seats[2].Put != 100 || h.ToAct() != 3 {
		t.Fatalf("blinds %d/%d, to act %d", h.Seats[1].Put, h.Seats[2].Put, h.ToAct())
	}
	l := h.Legal()
	if !l.Fold || l.Check || l.Call != 100 || !l.Wager || l.MinTo != 200 || l.MaxTo != 20000 {
		t.Fatalf("legal %+v", l)
	}
	// Everyone limps or completes; the big blind has the option to raise.
	for _, s := range []int{3, 4, 5, 0} {
		play(t, h, s, ActCall, 0)
	}
	play(t, h, 1, ActCall, 0)
	if l := h.Legal(); h.ToAct() != 2 || !l.Check || !l.Wager || l.MinTo != 200 {
		t.Fatalf("big blind's option: to act %d, legal %+v", h.ToAct(), l)
	}
	play(t, h, 2, ActCheck, 0)
	if h.Round() != 1 || h.ToAct() != 1 || len(h.Board()) != 3 {
		t.Fatalf("flop: round %d, to act %d, board %v", h.Round(), h.ToAct(), h.Board())
	}
	if l := h.Legal(); l.Fold || !l.Check || l.Raise || l.MinTo != 100 {
		t.Fatalf("flop, nothing bet: no fold, and the smallest bet is the big blind: %+v", l)
	}
	if err := h.Play(ActFold, 0); err == nil {
		t.Fatal("a fold with nothing to call was accepted")
	}
}

func TestRingHeadsUpOrder(t *testing.T) {
	h := newRing(t, []int{10000, 10000}, 1, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc")
	// Heads-up the button (seat 1) posts the small blind and acts first preflop...
	if h.Seats[1].Put != 50 || h.Seats[0].Put != 100 || h.ToAct() != 1 {
		t.Fatalf("heads-up blinds %d/%d, to act %d", h.Seats[1].Put, h.Seats[0].Put, h.ToAct())
	}
	play(t, h, 1, ActCall, 0)
	play(t, h, 0, ActCheck, 0)
	// ...and last after the flop.
	if h.ToAct() != 0 {
		t.Fatalf("flop: seat %d to act, want the big blind (0)", h.ToAct())
	}
}

func TestRingShortBigBlind(t *testing.T) {
	h := newRing(t, []int{20000, 20000, 30}, 0, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh")
	if !h.Seats[2].AllIn || h.Seats[2].Put != 30 {
		t.Fatalf("short big blind: %+v", h.Seats[2])
	}
	if l := h.Legal(); h.ToAct() != 0 || l.Call != 100 || l.MinTo != 200 {
		t.Fatalf("calling a short big blind is still the full big blind: to act %d, %+v", h.ToAct(), l)
	}
}

func TestRingMinRaise(t *testing.T) {
	h := newRing(t, []int{20000, 20000, 20000, 20000}, 0, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac")
	play(t, h, 3, ActBet, 350) // adds 250: the next raise must add 250
	if l := h.Legal(); l.MinTo != 600 {
		t.Fatalf("after a raise to 350 the min re-raise is to 600, got %+v", l)
	}
	if err := h.Play(ActBet, 599); err == nil {
		t.Fatal("a raise short of the minimum was accepted")
	}
	play(t, h, 0, ActBet, 600)
}

// A short all-in does not reopen the betting for a seat that already acted,
// but a seat that had not acted yet may still raise.
func TestRingShortAllInDoesNotReopen(t *testing.T) {
	// Seats 0..3, button 0: seat 1 SB, seat 2 BB, seat 3 first.
	h := newRing(t, []int{20000, 20000, 20000, 380}, 0, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac")
	play(t, h, 3, ActCall, 0)  // limps 100
	play(t, h, 0, ActBet, 300) // full raise, adds 200
	play(t, h, 1, ActFold, 0)  //
	play(t, h, 2, ActCall, 0)  // big blind calls 300
	play(t, h, 3, ActBet, 380) // all-in for 80 more: short of a full raise
	if l := h.Legal(); h.ToAct() != 0 || l.Wager || l.Call != 80 {
		t.Fatalf("the raiser answering a short all-in may only call or fold: to act %d, %+v", h.ToAct(), l)
	}
	play(t, h, 0, ActCall, 0)
	if l := h.Legal(); h.ToAct() != 2 || l.Wager {
		t.Fatalf("the big blind had acted too: no raise, to act %d, %+v", h.ToAct(), l)
	}
}

func TestRingShortAllInLetsUnactedSeatRaise(t *testing.T) {
	h := newRing(t, []int{20000, 20000, 20000, 20000, 250}, 0, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac Ad Ah")
	play(t, h, 3, ActBet, 200) // full raise, adds 100
	play(t, h, 4, ActBet, 250) // all-in, adds 50: short
	if l := h.Legal(); h.ToAct() != 0 || !l.Wager || l.MinTo != 350 {
		t.Fatalf("a seat yet to act may raise over a short all-in, by the last full raise: to act %d, %+v", h.ToAct(), l)
	}
}

// Three all-ins of 1,000, 3,000 and 5,000: the short stack has the best hand
// and wins the main pot, the middle stack the side pot, and the big stack
// keeps the 2,000 no one could call.
func TestRingSidePots(t *testing.T) {
	// Button 0 (A, 1000), seat 1 SB (B, 3000), seat 2 BB (C, 5000).
	h := newRing(t, []int{1000, 3000, 5000}, 0, 50, 100,
		"As Ah Ks Kh 2c 7d Ad Kd 9c 4h 3s")
	play(t, h, 0, ActBet, 1000)
	play(t, h, 1, ActBet, 3000)
	play(t, h, 2, ActCall, 0) // no one left to raise: the big stack may only call
	if !h.Over() || !h.Showdown() {
		t.Fatal("all-in preflop: the hand runs out")
	}
	if got := stacks(h); !eq(got, []int{3000, 4000, 2000}) {
		t.Fatalf("stacks %v, want [3000 4000 2000]", got)
	}
}

// A tie splits the pot; the odd chip goes to the first tied seat after the
// button.
func TestRingOddChip(t *testing.T) {
	// The board is a royal flush: every live hand plays it. Blinds 5/10,
	// 3 seats, button 0 calls, seat 1 (SB) folds, seat 2 checks: pot 25.
	h := newRing(t, []int{1000, 1000, 1000}, 0, 5, 10, "2c 3d 4h 5s 6c 7d As Ks Qs Js Ts")
	play(t, h, 0, ActCall, 0)
	play(t, h, 1, ActFold, 0)
	play(t, h, 2, ActCheck, 0)
	for !h.Over() {
		play(t, h, h.ToAct(), ActCheck, 0)
	}
	if got := stacks(h); !eq(got, []int{1002, 995, 1003}) {
		t.Fatalf("stacks %v, want [1002 995 1003]: 12 to seat 0, 13 (the odd chip) to seat 2", got)
	}
}

func TestRingUncalledBetReturns(t *testing.T) {
	h := newRing(t, []int{20000, 20000, 20000}, 0, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh")
	play(t, h, 0, ActBet, 20000)
	play(t, h, 1, ActFold, 0)
	play(t, h, 2, ActFold, 0)
	if !h.Over() || h.Showdown() {
		t.Fatal("the others folded: the hand is over without a showdown")
	}
	if got := stacks(h); !eq(got, []int{20150, 19950, 19900}) {
		t.Fatalf("stacks %v, want [20150 19950 19900]", got)
	}
}

// Many random hands with random legal moves: chips are conserved, no stack
// goes negative, what is won adds up to the pot, and every hand ends.
func TestRingRandomHandsConserveChips(t *testing.T) {
	r := rand.New(rand.NewPCG(1, 2))
	for n := 0; n < 20000; n++ {
		seats := 2 + r.IntN(8)
		st := make([]int, seats)
		total := 0
		for i := range st {
			st[i] = 1 + r.IntN(40000)
			total += st[i]
		}
		deck := r.Perm(52)
		cards := make([]Card, RingCards(seats))
		for i := range cards {
			cards[i] = Card(deck[i])
		}
		h, err := NewRingHand(st, r.IntN(seats), 50, 100, cards)
		if err != nil {
			t.Fatal(err)
		}
		for steps := 0; !h.Over(); steps++ {
			if steps > 200 {
				t.Fatalf("hand %d does not end", n)
			}
			l := h.Legal()
			var kinds []ActionKind
			if l.Fold {
				kinds = append(kinds, ActFold)
			}
			if l.Check {
				kinds = append(kinds, ActCheck)
			}
			if l.Call > 0 {
				kinds = append(kinds, ActCall)
			}
			if l.Wager {
				kinds = append(kinds, ActBet)
			}
			k := kinds[r.IntN(len(kinds))]
			to := 0
			if k == ActBet {
				to = l.MinTo + r.IntN(l.MaxTo-l.MinTo+1)
				if r.IntN(4) == 0 {
					to = l.MaxTo
				}
			}
			if err := h.Play(k, to); err != nil {
				t.Fatalf("hand %d: a legal move %v %d was refused: %v", n, k, to, err)
			}
		}
		sum, won := 0, 0
		for i, s := range h.Seats {
			if s.Stack < 0 {
				t.Fatalf("hand %d: seat %d stack %d", n, i, s.Stack)
			}
			sum += s.Stack
			won += h.Won()[i]
		}
		if sum != total || won != h.Pot() {
			t.Fatalf("hand %d: chips %d -> %d, won %d of a %d pot", n, total, sum, won, h.Pot())
		}
	}
}

// No seat is asked for a move that is not a decision. Heads-up, the small
// blind is all-in for 18 and the big blind owes nothing and has no one to
// bet against: the hand runs out at once, and the big blind risks only the
// 18 the small blind can match.
func TestRingNoMoveWhenNoOneCanBet(t *testing.T) {
	h := newRing(t, []int{18, 5747}, 0, 50, 100, "2c 3d Ah Ad 9c Jd Kh 6s 4c")
	if !h.Over() || !h.Showdown() {
		t.Fatalf("over %v, showdown %v, to act %d: the hand should have run out", h.Over(), h.Showdown(), h.ToAct())
	}
	if got := stacks(h); !eq(got, []int{0, 5765}) {
		t.Fatalf("stacks %v, want [0 5765]: aces win the 36-chip pot, 82 uncalled come back", got)
	}
}

// An all-in opening bet below the big blind is raised by at least a big
// blind (Robert's Rules, no-limit rule 2: "if the minimum bet is $100, and a
// player goes all-in on the flop for $20, a player may fold, call $20, or
// raise to at least a total of $120").
func TestRingShortOpeningAllIn(t *testing.T) {
	h := newRing(t, []int{20000, 130, 20000}, 0, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh")
	play(t, h, 0, ActCall, 0)
	play(t, h, 1, ActCall, 0)
	play(t, h, 2, ActCheck, 0)
	play(t, h, 1, ActBet, 30) // all it has left
	if l := h.Legal(); h.ToAct() != 2 || l.Call != 30 || !l.Wager || l.MinTo != 130 {
		t.Fatalf("over a 30 all-in opening bet: call 30 or raise to at least 130; to act %d, %+v", h.ToAct(), l)
	}
}

// Short all-ins that add up to a full raise reopen the betting for a seat
// that acted before them (Robert's Rules, no-limit rule 4).
func TestRingShortAllInsAddUpToAFullRaise(t *testing.T) {
	// Button 0. Seat 1 bets 100 on the flop, seat 2 is all-in to 150, seat 3
	// all-in to 200: each short of a full raise, together a full raise over
	// seat 1's 100.
	h := newRing(t, []int{20000, 20000, 250, 300}, 0, 50, 100, "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac")
	play(t, h, 3, ActCall, 0)
	play(t, h, 0, ActCall, 0)
	play(t, h, 1, ActCall, 0)
	play(t, h, 2, ActCheck, 0)
	play(t, h, 1, ActBet, 100)
	play(t, h, 2, ActBet, 150)
	play(t, h, 3, ActBet, 200)
	if l := h.Legal(); h.ToAct() != 0 || !l.Wager || l.MinTo != 300 {
		t.Fatalf("seat 0 has not acted on the flop: it may raise, to at least 300; to act %d, %+v", h.ToAct(), l)
	}
	play(t, h, 0, ActCall, 0)
	if l := h.Legal(); h.ToAct() != 1 || !l.Wager || l.MinTo != 300 {
		t.Fatalf("seat 1 bet 100 and now faces 200, a full raise: it may raise again; to act %d, %+v", h.ToAct(), l)
	}
}

// Pots at adjacent levels: all-ins of 300 and 301 make a main pot of 900
// and a 2-chip side pot that only the 301 stack and the caller reached.
func TestRingSidePotOneChipApart(t *testing.T) {
	h := newRing(t, []int{300, 301, 20000}, 0, 50, 100, "As Ah Ks Kh 2c 7d Ad Kd 9c 4h 3s")
	play(t, h, 0, ActBet, 300)
	play(t, h, 1, ActBet, 301)
	play(t, h, 2, ActCall, 0)
	if got := stacks(h); !eq(got, []int{900, 2, 19699}) {
		t.Fatalf("stacks %v, want [900 2 19699]: aces take the main pot, kings the 2-chip side pot", got)
	}
}

// HandName reads a seat's hole cards with the whole board.
func TestRingHandName(t *testing.T) {
	h := newRing(t, []int{1000, 1000, 1000}, 0, 5, 10, "As Ah Kh Ks 3c 4d Kc Kd 7h 2s 9c")
	for seat, want := range []string{"two pair", "four of a kind", "a pair"} {
		if got := h.HandName(seat); got != want {
			t.Errorf("seat %d: %q, want %q", seat, got, want)
		}
	}
}

// A clone plays on without touching the hand it was cloned from, and the
// two settle the same way when played the same way.
func TestRingClone(t *testing.T) {
	h := newRing(t, []int{1000, 3000, 5000}, 0, 50, 100,
		"As Ah Ks Kh 2c 7d Ad Kd 9c 4h 3s")
	play(t, h, 0, ActBet, 300)
	c := h.Clone()
	play(t, c, 1, ActBet, 3000)
	play(t, c, 2, ActCall, 0)
	play(t, c, 0, ActCall, 0)
	if !c.Over() || h.Over() || h.ToAct() != 1 || len(h.Log) != 1 || h.Seats[1].Stack != 2950 {
		t.Fatalf("the original moved with its clone: over %v, to act %d, log %d, seat 1 stack %d", h.Over(), h.ToAct(), len(h.Log), h.Seats[1].Stack)
	}
	play(t, h, 1, ActBet, 3000)
	play(t, h, 2, ActCall, 0)
	play(t, h, 0, ActCall, 0)
	if !eq(stacks(h), stacks(c)) || !eq(h.Won(), c.Won()) {
		t.Fatalf("same play, different results: %v %v vs %v %v", stacks(h), h.Won(), stacks(c), c.Won())
	}
}

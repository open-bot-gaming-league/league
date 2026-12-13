package sdk

import (
	"fmt"
	"math/rand/v2"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

func ringHand(t *testing.T, stacks []int, button int) *engine.RingHand {
	t.Helper()
	p := rand.New(rand.NewPCG(1, 2)).Perm(52)
	cs := make([]engine.Card, engine.RingCards(len(stacks)))
	for i := range cs {
		cs[i] = engine.Card(p[i])
	}
	h, err := engine.NewRingHand(stacks, button, 50, 100, cs)
	if err != nil {
		t.Fatal(err)
	}
	return h
}

// A ring State shows every chair and the button; the heads-up fields stay 0.
func TestRingState(t *testing.T) {
	h := ringHand(t, []int{20000, 20000, 20000, 150}, 3)
	// Button 3, small blind 0, big blind 1; seat 2 is first to act.
	if err := PlayRing(h, Action{Kind: Raise, To: 300}); err != nil {
		t.Fatal(err)
	}
	if err := PlayRing(h, Action{Kind: Call}); err != nil { // seat 3, all-in for 150
		t.Fatal(err)
	}
	if err := PlayRing(h, Action{Kind: Fold}); err != nil { // seat 0
		t.Fatal(err)
	}
	s := RingState(h, 7, 1, 100, nil)
	if s.Hand != 7 || s.Seat != 1 || s.Button != 3 || s.Round != Preflop || s.Hole != h.Seats[1].Hole {
		t.Fatalf("hand %d seat %d button %d round %v", s.Hand, s.Seat, s.Button, s.Round)
	}
	want := []SeatState{{19950, 50, true}, {19900, 100, false}, {19700, 300, false}, {0, 150, false}}
	for i, w := range want {
		if s.Seats[i] != w {
			t.Fatalf("seat %d: %+v, want %+v", i, s.Seats[i], w)
		}
	}
	if s.Pot != 600 || s.Stack != 19900 || s.InRound != 100 || s.OppStack != 0 || s.OppInRound != 0 {
		t.Fatalf("pot %d stack %d in round %d opp %d/%d", s.Pot, s.Stack, s.InRound, s.OppStack, s.OppInRound)
	}
	if s.Legal != (Legal{Fold: true, Call: 200, MinTo: 500, MaxTo: 20000}) {
		t.Fatalf("legal %+v", s.Legal)
	}
	if len(s.History) != 3 || s.History[0] != (Event{Seat: 2, Round: Preflop, Kind: Raise, To: 300, Cost: 300}) {
		t.Fatalf("history %+v", s.History)
	}
}

// Two seats at a ring fill the heads-up fields too.
func TestRingStateHeadsUp(t *testing.T) {
	h := ringHand(t, []int{20000, 5000}, 0)
	s := RingState(h, 1, 0, 100, nil)
	if s.OppStack != 4900 || s.OppInRound != 100 || s.Stack != 19950 || s.InRound != 50 {
		t.Fatalf("%+v", s)
	}
}

// Facing at a ring: a raise answered by a call is still faced by the seats
// after them, and the blinds alone are not.
func TestRingFacing(t *testing.T) {
	h := ringHand(t, []int{20000, 20000, 20000, 20000}, 2)
	// Button 2: seat 3 small blind, seat 0 big blind, seat 1 first to act.
	if s := RingState(h, 1, 1, 100, nil); s.Facing() {
		t.Fatal("the big blind alone is faced")
	}
	for _, a := range []Action{{Kind: Call}, {Kind: Raise, To: 300}, {Kind: Call}} { // seats 1, 2, 3
		if err := PlayRing(h, a); err != nil {
			t.Fatal(err)
		}
	}
	if s := RingState(h, 1, 0, 100, nil); !s.Facing() || s.Legal.Call != 200 {
		t.Fatalf("seat 0 owes %d to seat 2's raise, answered by seat 3's call: Facing %v", s.Legal.Call, s.Facing())
	}
}

// playRing plays hands hands at a table of len(seats) chairs. Unlike a
// league table, which carries stacks from hand to hand, every hand starts
// each seat at start chips; the button moves one seat on, and the seed
// picks the cards and seeds each seat's State.Rand. It stops at the first
// move the engine refuses.
func playRing(seats []Bot, hands, start int, seed uint64) error {
	n := len(seats)
	deck := rand.New(rand.NewPCG(seed, 0))
	rands := make([]*rand.Rand, n)
	for i := range rands {
		rands[i] = rand.New(rand.NewPCG(seed, uint64(i)+1))
	}
	for k := 1; k <= hands; k++ {
		stacks := make([]int, n)
		for i := range stacks {
			stacks[i] = start
		}
		p := deck.Perm(52)
		cs := make([]engine.Card, engine.RingCards(n))
		for i := range cs {
			cs[i] = engine.Card(p[i])
		}
		h, err := engine.NewRingHand(stacks, (k-1)%n, 50, 100, cs)
		if err != nil {
			return err
		}
		for !h.Over() {
			seat := h.ToAct()
			if err := PlayRing(h, seats[seat].Act(RingState(h, k, seat, 100, rands[seat]))); err != nil {
				return fmt.Errorf("hand %d, seat %d: %w", k, seat, err)
			}
		}
	}
	return nil
}

// watcher checks every ring State it is shown, then plays Random.
type watcher struct {
	t     *testing.T
	seen  int
	kinds map[Kind]int
}

func (w *watcher) Act(s State) Action {
	w.t.Helper()
	w.seen++
	const start = 10000
	total, most := s.Pot, 0
	for _, x := range s.Seats {
		total += x.Stack
		most = max(most, x.InRound)
		if x.Stack < 0 {
			w.t.Fatalf("a seat below zero: %+v", s.Seats)
		}
	}
	if total != start*len(s.Seats) || s.BigBlind != 100 {
		w.t.Fatalf("chips do not add up: %+v", s)
	}
	if s.Seats[s.Seat] != (SeatState{Stack: s.Stack, InRound: s.InRound}) || s.Button < 0 || s.Button >= len(s.Seats) {
		w.t.Fatalf("seats %+v, button %d, against %+v", s.Seats, s.Button, s)
	}
	if call := min(most-s.InRound, s.Stack); call != s.Legal.Call || (call > 0) != s.Legal.Fold || (call == 0) != s.Legal.Check {
		w.t.Fatalf("legal %+v with %d in against %d", s.Legal, s.InRound, most)
	}
	if s.Legal.CanRaise() && (s.Legal.MinTo <= most || s.Legal.MaxTo != s.InRound+s.Stack) {
		w.t.Fatalf("raise range %+v with %d in, %d behind", s.Legal, s.InRound, s.Stack)
	}
	if want := []int{0, 3, 4, 5}[s.Round]; len(s.Board) != want {
		w.t.Fatalf("%s with %d board cards", s.Round, len(s.Board))
	}
	if n := len(s.History); n > 0 && s.History[n-1].Seat == s.Seat && s.History[n-1].Round == s.Round {
		w.t.Fatalf("acting twice in a row: %+v", s.History)
	}
	a := Random{}.Act(s)
	w.kinds[a.Kind]++
	return a
}

// Every State a bot sees at a six-seat table is consistent, and Random's
// moves, made with the helpers, are all legal (the engine refuses
// anything else, which would end the table with an error).
func TestRingStatesAndHelpers(t *testing.T) {
	w := &watcher{t: t, kinds: map[Kind]int{}}
	if err := playRing([]Bot{w, Random{}, Random{}, Random{}, Random{}, Random{}}, 2000, 10000, 3); err != nil {
		t.Fatal(err)
	}
	for k := Fold; k <= Raise; k++ {
		if w.kinds[k] == 0 {
			t.Errorf("no %s seen in %d decisions", k, w.seen)
		}
	}
}

// PlayRing refuses a move the hand does not allow, saying which, and
// changes nothing.
func TestPlayRingRefusesBadMoves(t *testing.T) {
	for _, tc := range []struct {
		a    Action
		want string
	}{
		{Action{Kind: Raise, To: 1}, "raise to 1"},
		{Action{Kind: Check}, "no check here"},
		{Action{Kind: 9}, "no move kind 9"},
	} {
		h := ringHand(t, []int{20000, 20000, 20000}, 0)
		before := len(h.Log)
		if err := PlayRing(h, tc.a); err == nil || !strings.Contains(err.Error(), tc.want) || len(h.Log) != before {
			t.Errorf("%v: %v (%d moves logged), want an error with %q", tc.a, err, len(h.Log)-before, tc.want)
		}
	}
}

// oddSizer bets or raises to one chip over the minimum whenever it can
// (sizes no menu has), and remembers each "to" it asked for.
type oddSizer struct{ asked []int }

func (o *oddSizer) Act(s State) Action {
	if s.Legal.CanRaise() && s.Legal.MinTo < s.Legal.MaxTo {
		o.asked = append(o.asked, s.Legal.MinTo+1)
		return Action{Kind: Raise, To: s.Legal.MinTo + 1}
	}
	return s.CheckOrCall()
}

// recorder calls, and notes every raise another seat made, as its States
// show them.
type recorder struct{ raises map[[3]int]int }

func (r *recorder) Act(s State) Action {
	for i, e := range s.History {
		if e.Seat != s.Seat && e.Kind == Raise {
			r.raises[[3]int{s.Hand, i, e.Seat}] = e.To
		}
	}
	return s.CheckOrCall()
}

// Betting is open: any whole "raise to" in [MinTo, MaxTo] is a legal
// move, played as asked, not rounded to a menu size. MinTo+1 goes
// through the engine end to end and the other seats see exactly it.
func TestRingOddSizesAreAccepted(t *testing.T) {
	odd, rec := &oddSizer{}, &recorder{raises: map[[3]int]int{}}
	if err := playRing([]Bot{odd, rec, rec, rec, rec, rec}, 400, 10000, 1); err != nil {
		t.Fatal(err)
	}
	seen := map[int]int{}
	for k, to := range rec.raises {
		if k[2] == 0 {
			seen[to]++
		}
	}
	asked := map[int]int{}
	for _, to := range odd.asked {
		asked[to]++
	}
	if len(odd.asked) < 200 {
		t.Fatalf("only %d odd raises asked for", len(odd.asked))
	}
	// Every odd size the others saw was one asked for: the recorders
	// share one map, keyed by hand, event and seat, so each raise counts
	// once (and raises a hand ended on are never seen: hence <=).
	for to, n := range seen {
		if n > asked[to] {
			t.Fatalf("the others saw a raise to %d %d times; asked for %d times", to, n, asked[to])
		}
	}
	if len(seen) == 0 || seen[201] == 0 { // an open over the big blind: a min-raise to 200, so 201
		t.Fatalf("no raise to 201 seen: %v", seen)
	}
}

package session

import (
	"errors"
	"math/rand/v2"
	"reflect"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func six(p sdk.Bot) []sdk.Bot { return []sdk.Bot{p, p, p, p, p, p} }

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

// Chips are conserved across hands, rebuys and the cap: every seat's net
// (its chips off the table counted) adds up to zero, a seat is topped back
// to 200 bb only at zero, one above 400 bb starts the next hand at 400 bb
// with the rest moved off, and both happen.
func TestRebuyInPlace(t *testing.T) {
	var rec recorder
	res, err := Play(Config{Seed: 7, Players: six(Random{}), HandCap: 2000, OnHand: rec.on})
	if err != nil {
		t.Fatal(err)
	}
	sum, rebuys, off := 0, 0, 0
	for _, e := range res.Entries {
		sum += e.Net
		rebuys += e.Rebuys
		off += e.Off
		if e.Bought != BuyIn*(1+e.Rebuys) || e.Net != e.Stack+e.Off-e.Bought {
			t.Fatalf("chair %d bought %d with %d rebuys, net %d", e.Chair, e.Bought, e.Rebuys, e.Net)
		}
	}
	if sum != 0 {
		t.Fatalf("nets add up to %d, not 0", sum)
	}
	if rebuys == 0 || off == 0 {
		t.Fatalf("in 2,000 hands of Random %d rebuys and %d chips moved off: the test covers too little", rebuys, off)
	}
	// A seat that ended a hand with chips starts the next with the same
	// chips, up to the cap; above it, the rest moves off. The hands' results
	// add up to the seat's net, the moves off changing none of them.
	won := make([]int, 6)
	for k := 0; k < len(rec.hands); k++ {
		for i := range won {
			won[i] += rec.hands[k].Net[i]
		}
		if k == 0 {
			continue
		}
		for i, s := range rec.hands[k-1].Stacks {
			start := rec.hands[k].Stacks[i] - rec.hands[k].Net[i]
			moved := rec.hands[k].Off[i] - rec.hands[k-1].Off[i]
			switch {
			case s == 0 && (start != BuyIn || moved != 0),
				s > 0 && s <= Cap && (start != s || moved != 0),
				s > Cap && (start != Cap || moved != s-Cap):
				t.Fatalf("hand %d seat %d: ended %d, next started %d with %d moved off", k+1, i, s, start, moved)
			}
		}
	}
	for i, e := range res.Entries {
		if won[i] != e.Net {
			t.Fatalf("chair %d: hands add up to %d, net %d", i, won[i], e.Net)
		}
	}
}

// The cap's edge: before the deal a seat with exactly 400 bb, or one chip
// less, keeps its chips; one with a chip more keeps 400 bb and moves the
// chip off, its net unchanged by the move.
func TestCapAtExactly400BB(t *testing.T) {
	var rec recorder
	tb, err := NewTable(Config{Seed: 7, Players: six(Random{}), HandCap: 1, OnHand: rec.on})
	if err != nil {
		t.Fatal(err)
	}
	for i, chips := range []int{Cap - 1, Cap, Cap + 1, Cap + 5000, BuyIn, 1} {
		tb.res.Entries[i].Stack = chips
	}
	before := tb.Result()
	if err := tb.Advance(); err != nil {
		t.Fatal(err)
	}
	h, _ := tb.Hand()
	after := tb.Result()
	for i, want := range []struct{ start, off int }{{Cap - 1, 0}, {Cap, 0}, {Cap, 1}, {Cap, 5000}, {BuyIn, 0}, {1, 0}} {
		if got := Start(h, i); got != want.start || after.Entries[i].Off != want.off {
			t.Errorf("seat %d: started %d with %d off, want %d and %d", i, got, after.Entries[i].Off, want.start, want.off)
		}
	}
	for i, e := range after.Entries { // the move off is no part of the net's change: the hand's result is all of it
		if e.Net != before.Entries[i].Net+rec.hands[0].Net[i] || rec.hands[0].Off[i] != e.Off {
			t.Errorf("seat %d: net %d before, %d after a hand of %+d; off %d, the hand says %d", i, before.Entries[i].Net, e.Net,
				rec.hands[0].Net[i], e.Off, rec.hands[0].Off[i])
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

// dies plays Caller and faults in hand at (0: before the first hand),
// as a wasm bot that breaks: from then on it checks or folds. Its fault in
// a hand is a trap, or kind if set.
type dies struct {
	name  string
	at    int
	kind  arena.FaultKind
	fault *arena.Fault
}

func (d *dies) Act(s sdk.State) sdk.Action {
	if d.fault != nil {
		return s.CheckOrFold()
	}
	if s.Hand == d.at {
		kind := d.kind
		if kind == "" {
			kind = arena.FaultTrap
		}
		d.fault = &arena.Fault{Kind: kind, Hand: s.Hand, Detail: d.name}
		return s.CheckOrFold()
	}
	return s.CheckOrCall()
}

func (d *dies) Fault() *arena.Fault {
	if d.at == 0 && d.fault == nil {
		d.fault = &arena.Fault{Kind: arena.FaultStart, Detail: d.name}
	}
	return d.fault
}

// replacements are the defenders a table draws, in order, and the ks it asked for.
type replacements struct {
	bots  []sdk.Bot
	asked []int
}

func (r *replacements) next(k int) (sdk.Bot, error) {
	r.asked = append(r.asked, k)
	return r.bots[k-1], nil
}

// netsAddUp checks that every entry's net is its stack less what it bought,
// and that the nets add up to zero: chips that left with a seat count.
func netsAddUp(t *testing.T, res Result) {
	t.Helper()
	sum := 0
	for _, e := range res.Entries {
		if e.Net != e.Stack+e.Off-e.Bought {
			t.Fatalf("entry %+v", e)
		}
		sum += e.Net
	}
	if sum != 0 {
		t.Fatalf("nets add up to %d", sum)
	}
}

// With EndOnOutgrowth a seat that outgrows its memory, a defender or the
// challenger, ends the table after the hand it outgrew in, which counts:
// it is not replaced. A seat's other faults stand it up as before, and
// without EndOnOutgrowth a memory fault does too.
func TestOutgrowthEndsTheTable(t *testing.T) {
	for _, chair := range []int{3, 0} {
		d := &dies{name: "d", at: 5, kind: arena.FaultMemory}
		r := &replacements{bots: []sdk.Bot{Caller{}}}
		ps := six(Random{})
		ps[chair] = d
		res, err := Play(Config{Seed: 1, Players: ps, Challenger: 0, HandCap: 50, Replace: r.next, EndOnOutgrowth: true})
		if err != nil {
			t.Fatal(err)
		}
		if res.Stopped != "outgrowth" || res.Hands != 5 || len(r.asked) != 0 || res.Entries[chair].Fault == nil ||
			res.Entries[chair].Fault.Kind != arena.FaultMemory {
			t.Fatalf("chair %d: stopped %q after %d hands, replacements %v, entry %+v", chair, res.Stopped, res.Hands, r.asked, res.Entries[chair])
		}
		netsAddUp(t, res)
	}
	for _, c := range []struct {
		kind arena.FaultKind
		end  bool
	}{{arena.FaultTrap, true}, {arena.FaultMemory, false}} {
		r := &replacements{bots: []sdk.Bot{Caller{}}}
		ps := six(Random{})
		ps[3] = &dies{name: "d", at: 5, kind: c.kind}
		res, err := Play(Config{Seed: 1, Players: ps, Challenger: 0, HandCap: 50, Replace: r.next, EndOnOutgrowth: c.end})
		if err != nil {
			t.Fatal(err)
		}
		if res.Stopped != "cap" || res.Hands != 50 || len(r.asked) != 1 {
			t.Fatalf("%s fault, EndOnOutgrowth %v: stopped %q after %d hands, replacements %v", c.kind, c.end, res.Stopped, res.Hands, r.asked)
		}
	}
}

// A defender that faults plays out the hand checking or folding, stands up
// with its chips after it, and the next replacement sits down in its chair
// for the next hand with a buy-in.
func TestDefenderFaultStandsUp(t *testing.T) {
	d := &dies{name: "d", at: 5}
	r := &replacements{bots: []sdk.Bot{Caller{}}}
	ps := six(Random{})
	ps[3] = d
	var rec recorder
	res, err := Play(Config{Seed: 3, Players: ps, Replace: r.next, HandCap: 40, OnHand: rec.on})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 40 || res.Stopped != "cap" || len(res.Entries) != 7 || !reflect.DeepEqual(r.asked, []int{1}) {
		t.Fatalf("%d hands (%s), %d entries, replacements asked %v", res.Hands, res.Stopped, len(res.Entries), r.asked)
	}
	gone, sub := res.Entries[3], res.Entries[6]
	if gone.Player != d || gone.From != 1 || gone.To != 5 || gone.Fault == nil || gone.Fault.Detail != "d" {
		t.Fatalf("the defender that faulted: %+v", gone)
	}
	if gone.Stack != rec.hands[4].Stacks[3] {
		t.Fatalf("it left with %d, but ended hand 5 with %d", gone.Stack, rec.hands[4].Stacks[3])
	}
	if sub.Chair != 3 || sub.Player != (Caller{}) || sub.From != 6 || sub.To != 40 || sub.Fault != nil {
		t.Fatalf("the replacement: %+v", sub)
	}
	if start := rec.hands[5].Stacks[3] - rec.hands[5].Net[3]; start != BuyIn {
		t.Fatalf("the replacement started hand 6 with %d, not a buy-in", start)
	}
	netsAddUp(t, res)
}

// A challenger that faults ends the table after that hand, and the hands it
// played count.
func TestChallengerFaultEndsTable(t *testing.T) {
	d := &dies{name: "c", at: 9}
	ps := six(Random{})
	ps[2] = d
	res, err := Play(Config{Seed: 3, Players: ps, Challenger: 2, HandCap: 40})
	if err != nil {
		t.Fatal(err)
	}
	c := res.Entries[2]
	if res.Hands != 9 || res.Stopped != "fault" || !c.Challenger || c.To != 9 || c.Fault == nil || len(res.Entries) != 6 {
		t.Fatalf("%d hands (%s), challenger %+v", res.Hands, res.Stopped, c)
	}
	netsAddUp(t, res)
}

// A defender that fails to load never plays: it stands up before hand 1,
// and so does a replacement that fails too.
func TestDefenderFaultAtLoad(t *testing.T) {
	r := &replacements{bots: []sdk.Bot{&dies{name: "r1"}, Caller{}}}
	ps := six(Random{})
	ps[5] = &dies{name: "d"}
	res, err := Play(Config{Seed: 3, Players: ps, Replace: r.next, HandCap: 10})
	if err != nil {
		t.Fatal(err)
	}
	if len(res.Entries) != 8 || !reflect.DeepEqual(r.asked, []int{1, 2}) {
		t.Fatalf("%d entries, replacements asked %v", len(res.Entries), r.asked)
	}
	for _, e := range res.Entries[5:7] {
		if e.Chair != 5 || e.From != 1 || e.To != 0 || e.Stack != BuyIn || e.Net != 0 || e.Fault == nil || e.Fault.Kind != arena.FaultStart {
			t.Fatalf("a bot that never loaded: %+v", e)
		}
	}
	if e := res.Entries[7]; e.Chair != 5 || e.From != 1 || e.To != 10 {
		t.Fatalf("the replacement that loaded: %+v", e)
	}
	netsAddUp(t, res)
}

// A pool whose every bot faults at load ends the table with an error, and a
// defender that faults at a table with no replacements does too.
func TestReplacementsRunOut(t *testing.T) {
	r := &replacements{}
	for range maxReplace + 1 {
		r.bots = append(r.bots, &dies{name: "x"})
	}
	ps := six(Random{})
	ps[1] = &dies{name: "d"}
	if _, err := Play(Config{Seed: 3, Players: ps, Replace: r.next, HandCap: 10}); err == nil || len(r.asked) != maxReplace {
		t.Fatalf("err %v after %d replacements", err, len(r.asked))
	}
	ps[1] = &dies{name: "d", at: 2}
	if _, err := Play(Config{Seed: 3, Players: ps, HandCap: 10}); err == nil {
		t.Fatal("a defender faulted with no replacements, and the table played on")
	}
}

// A fault in the last hand is in the result, with no one drawn to replace it.
func TestFaultInLastHand(t *testing.T) {
	r := &replacements{}
	ps := six(Random{})
	ps[4] = &dies{name: "d", at: 10}
	res, err := Play(Config{Seed: 3, Players: ps, Replace: r.next, HandCap: 10})
	if err != nil {
		t.Fatal(err)
	}
	if res.Stopped != "cap" || len(res.Entries) != 6 || res.Entries[4].Fault == nil || len(r.asked) != 0 {
		t.Fatalf("%s, %d entries, fault %v, asked %v", res.Stopped, len(res.Entries), res.Entries[4].Fault, r.asked)
	}
	ps[4], ps[0] = Random{}, &dies{name: "c", at: 10}
	res, err = Play(Config{Seed: 3, Players: ps, Replace: r.next, HandCap: 10})
	if err != nil || res.Hands != 10 || res.Stopped != "cap" || res.Entries[0].Fault == nil {
		t.Fatalf("a challenger fault in the last hand: err %v, %d hands (%s), fault %v", err, res.Hands, res.Stopped, res.Entries[0].Fault)
	}
}

// The cutoff comes before replacements: a defender that faults in the last
// hand before a Stop is recorded, and no replacement is drawn for a hand
// that will not be played. A challenger's fault still names the stop.
func TestStopBeforeReplacing(t *testing.T) {
	r := &replacements{}
	ps := six(Random{})
	ps[3] = &dies{name: "d", at: 1}
	stop := func(played int) bool { return played >= 1 }
	res, err := Play(Config{Seed: 3, Players: ps, Replace: r.next, HandCap: 10, Stop: stop})
	if err != nil || res.Hands != 1 || res.Stopped != "stop" || len(r.asked) != 0 || res.Entries[3].Fault == nil {
		t.Fatalf("err %v, %d hands (%s), replacements asked %v, fault %v", err, res.Hands, res.Stopped, r.asked, res.Entries[3].Fault)
	}
	ps[3] = &dies{name: "d", at: 1}
	if _, err := Play(Config{Seed: 3, Players: ps, HandCap: 10, Stop: stop}); err != nil {
		t.Fatalf("no replacement was needed, but: %v", err)
	}
	ps[0], ps[3] = &dies{name: "c", at: 1}, Random{}
	res, err = Play(Config{Seed: 3, Players: ps, Replace: r.next, HandCap: 10, Stop: stop})
	if err != nil || res.Hands != 1 || res.Stopped != "fault" {
		t.Fatalf("challenger fault and a stop: err %v, %d hands (%s)", err, res.Hands, res.Stopped)
	}
}

// person is a Submitter: its moves come by Submit while here is true, and
// once it has gone the table asks it, and it checks or folds.
type person struct{ here bool }

func (p *person) Submits() bool              { return p.here }
func (p *person) Act(s sdk.State) sdk.Action { return s.CheckOrFold() }

// A table with a Submitter plays exactly as Play with a bot in that chair
// when the moves submitted are the bot's, and Advance stops at each of
// them.
func TestSubmitMatchesPlay(t *testing.T) {
	ps := six(Random{})
	ps[2] = Caller{}
	var want, got []HandRecord // whole: each hand's cards, moves and results
	keep := func(to *[]HandRecord) func(HandRecord) { return func(h HandRecord) { *to = append(*to, h) } }
	if _, err := Play(Config{Seed: 7, Players: ps, HandCap: 30, OnHand: keep(&want)}); err != nil {
		t.Fatal(err)
	}
	ps[2] = &person{here: true}
	tb, err := NewTable(Config{Seed: 7, Players: ps, HandCap: 30, OnHand: keep(&got)})
	if err != nil {
		t.Fatal(err)
	}
	waits := 0
	for !tb.Done() {
		if err := tb.Advance(); err != nil {
			t.Fatal(err)
		}
		c, ok := tb.Waiting()
		if !ok {
			continue
		}
		waits++
		h, k := tb.Hand()
		if c != 2 || h.ToAct() != 2 {
			t.Fatalf("hand %d waits for chair %d, to act %d", k, c, h.ToAct())
		}
		a := Caller{}.Act(sdk.RingState(h, k, c, BigBlind, nil))
		if err := tb.Submit(c, k, len(h.Log), a); err != nil {
			t.Fatal(err)
		}
	}
	if waits == 0 || len(got) != 30 || !reflect.DeepEqual(got, want) {
		t.Fatalf("%d waits; the hands differ from Play's", waits)
	}
}

// Submit refuses a move for another hand, step or chair, and an illegal
// move, and none of them changes the hand.
func TestSubmitRefuses(t *testing.T) {
	ps := six(Random{})
	ps[0] = &person{here: true}
	tb, err := NewTable(Config{Seed: 7, Players: ps, HandCap: 5})
	if err != nil {
		t.Fatal(err)
	}
	if err := tb.Submit(0, 1, 0, sdk.Action{Kind: sdk.Fold}); !errors.Is(err, ErrStale) {
		t.Fatalf("a move before the first hand: %v", err)
	}
	for {
		if err := tb.Advance(); err != nil {
			t.Fatal(err)
		}
		if _, ok := tb.Waiting(); ok {
			break
		}
		if tb.Done() {
			t.Fatal("the table ended without waiting for the person")
		}
	}
	h, k := tb.Hand()
	step := len(h.Log)
	for _, bad := range []struct{ chair, hand, step int }{{1, k, step}, {0, k + 1, step}, {0, k, step + 1}, {0, k, step - 1}} {
		if err := tb.Submit(bad.chair, bad.hand, bad.step, sdk.Action{Kind: sdk.Fold}); !errors.Is(err, ErrStale) {
			t.Fatalf("submit %+v: %v", bad, err)
		}
	}
	if err := tb.Submit(0, k, step, sdk.Action{Kind: sdk.Raise, To: 1}); err == nil || errors.Is(err, ErrStale) {
		t.Fatalf("a bet below the minimum: %v", err)
	}
	if c, ok := tb.Waiting(); !ok || c != 0 || len(h.Log) != step {
		t.Fatalf("after refusals: waiting %d %v, %d actions (was %d)", c, ok, len(h.Log), step)
	}
	move := sdk.RingState(h, k, 0, BigBlind, nil).CheckOrFold()
	if err := tb.Submit(0, k, step, move); err != nil {
		t.Fatal(err)
	}
	if err := tb.Submit(0, k, step, move); !errors.Is(err, ErrStale) {
		t.Fatalf("the same move twice: %v", err)
	}
}

// A Submitter that has gone is asked like a bot, and Play cannot play a
// table that waits for one.
func TestSubmitterGone(t *testing.T) {
	ps := six(Random{})
	ps[1] = &person{}
	if res, err := Play(Config{Seed: 7, Players: ps, HandCap: 20}); err != nil || res.Hands != 20 {
		t.Fatalf("a gone person: err %v, %d hands", err, res.Hands)
	}
	ps[1] = &person{here: true}
	if _, err := Play(Config{Seed: 7, Players: ps, HandCap: 20}); err == nil {
		t.Fatal("Play played a table waiting for a move")
	}
}

// illegal answers with a move no table allows.
type illegal struct{}

func (illegal) Act(sdk.State) sdk.Action { return sdk.Action{Kind: sdk.Raise, To: 1} }

// A move that cannot be played ends the table for good: Done, Stopped
// "error", and every later Advance and Submit gives the same error.
func TestErrorEndsTable(t *testing.T) {
	ps := six(Random{})
	ps[4] = illegal{}
	tb, err := NewTable(Config{Seed: 7, Players: ps, HandCap: 50})
	if err != nil {
		t.Fatal(err)
	}
	var first error
	for range 100 {
		if first = tb.Advance(); first != nil {
			break
		}
	}
	if first == nil {
		t.Fatal("the illegal bot never got to act")
	}
	res := tb.Result()
	if !tb.Done() || res.Stopped != "error" {
		t.Fatalf("after %v: done %v, stopped %q", first, tb.Done(), res.Stopped)
	}
	h, k := tb.Hand()
	if again := tb.Advance(); again != first {
		t.Fatalf("Advance again: %v", again)
	}
	if again := tb.Submit(h.ToAct(), k, len(h.Log), sdk.Action{Kind: sdk.Fold}); again != first {
		t.Fatalf("Submit after: %v", again)
	}
	if _, err := Play(Config{Seed: 7, Players: ps, HandCap: 50}); err == nil {
		t.Fatal("Play returned no error")
	}
}

// Swap seats a player in a defender's chair from the next hand: the one
// there finishes the hand in play and leaves with its chips; the new one
// sits down with a buy-in. A later Swap before then replaces an earlier;
// the challenger's chair is refused; a swapped-out bot that had faulted
// keeps its Fault.
func TestSwap(t *testing.T) {
	ps := six(Random{})
	d := &dies{name: "d", at: 2}
	ps[4] = d
	var rec recorder
	tb, err := NewTable(Config{Seed: 5, Players: ps, HandCap: 10, OnHand: rec.on})
	if err != nil {
		t.Fatal(err)
	}
	if err := tb.Swap(0, Caller{}); err == nil {
		t.Fatal("swapped the challenger")
	}
	for _, bad := range []int{-1, 6} {
		if err := tb.Swap(bad, Caller{}); err == nil {
			t.Fatalf("swapped chair %d", bad)
		}
	}
	if err := tb.Advance(); err != nil { // hand 1, played whole
		t.Fatal(err)
	}
	if err := tb.Swap(2, Random{}); err != nil {
		t.Fatal(err)
	}
	if err := tb.Swap(2, Caller{}); err != nil { // replaces the first
		t.Fatal(err)
	}
	if tb.Swap(3, Caller{}) != nil || tb.Swap(3, nil) != nil { // taken back: chair 3 keeps its bot
		t.Fatal("swap and take back chair 3")
	}
	for range 2 { // hands 2 and 3: d faults in hand 2 and is swapped before 3
		if err := tb.Advance(); err != nil {
			t.Fatal(err)
		}
		if _, k := tb.Hand(); k == 2 {
			if err := tb.Swap(4, Caller{}); err != nil {
				t.Fatal(err)
			}
		}
	}
	res := tb.Result()
	if len(res.Entries) != 8 {
		t.Fatalf("%d entries, want 6 + 2", len(res.Entries))
	}
	out, in := res.Entries[2], res.Entries[6]
	if out.To != 1 || out.Stack != rec.hands[0].Stacks[2] || out.Fault != nil {
		t.Fatalf("the bot swapped out: %+v (ended hand 1 with %d)", out, rec.hands[0].Stacks[2])
	}
	if in.Chair != 2 || in.Player != (Caller{}) || in.From != 2 || in.To != 3 || tb.Seated(2).Player != (Caller{}) {
		t.Fatalf("the bot swapped in: %+v", in)
	}
	if start := rec.hands[1].Stacks[2] - rec.hands[1].Net[2]; start != BuyIn {
		t.Fatalf("it started hand 2 with %d, not a buy-in", start)
	}
	if f := res.Entries[4]; f.Player != d || f.Fault == nil || f.To != 2 || res.Entries[7].Chair != 4 || res.Entries[7].From != 3 {
		t.Fatalf("the faulted bot swapped out: %+v, then %+v", f, res.Entries[7])
	}
	netsAddUp(t, res)
}

// A player swapped out is given to Retire before its successor sits down.
func TestSwapRetires(t *testing.T) {
	var retired []sdk.Bot
	ps := six(Random{})
	old := &dies{name: "old", at: 1000}
	ps[3] = old
	tb, err := NewTable(Config{Seed: 3, Players: ps, HandCap: 3, Retire: func(p sdk.Bot) { retired = append(retired, p) }})
	if err != nil {
		t.Fatal(err)
	}
	if err := tb.Advance(); err != nil {
		t.Fatal(err)
	}
	if err := tb.Swap(3, Caller{}); err != nil {
		t.Fatal(err)
	}
	if len(retired) != 0 {
		t.Fatal("retired before the hand ended")
	}
	if err := tb.Advance(); err != nil {
		t.Fatal(err)
	}
	if len(retired) != 1 || retired[0] != old || tb.Seated(3).Player != (Caller{}) {
		t.Fatalf("retired %v; chair 3 holds %v", retired, tb.Seated(3).Player)
	}
}

// A table that replaces the busted stands up a bot left with no chips and
// seats Replace's next bot with a buy-in; a seat whose moves come by Submit
// rebuys in place, and so does the challenger's bot. With no challenger,
// every bot's chair is a defender's.
func TestReplaceBusted(t *testing.T) {
	for _, challenger := range []int{NoChallenger, 0} {
		var asked, retired int
		next := func(k int) (sdk.Bot, error) {
			if retired != asked+1 {
				t.Fatalf("replacement %d asked for with %d retired", k, retired)
			}
			asked++
			return Random{}, nil
		}
		ps := six(Random{})
		ps[2] = &person{here: true}
		tb, err := NewTable(Config{Seed: 7, Players: ps, Challenger: challenger, Replace: next, ReplaceBusted: true, HandCap: 1500,
			Retire: func(sdk.Bot) { retired++ }})
		if err != nil {
			t.Fatal(err)
		}
		r := rand.New(rand.NewPCG(7, 2))
		for !tb.Done() {
			if err := tb.Advance(); err != nil {
				t.Fatal(err)
			}
			if c, ok := tb.Waiting(); ok {
				h, k := tb.Hand()
				if err := tb.Submit(c, k, len(h.Log), Random{}.Act(sdk.RingState(h, k, c, BigBlind, r))); err != nil {
					t.Fatal(err)
				}
			}
		}
		res := tb.Result()
		per := map[int][]Entry{}
		for _, e := range res.Entries {
			per[e.Chair] = append(per[e.Chair], e)
		}
		if asked == 0 || len(res.Entries) != 6+asked {
			t.Fatalf("challenger %d: %d replacements, %d entries", challenger, asked, len(res.Entries))
		}
		for c, es := range per {
			keeps := c == 2 || c == challenger // rebuys in place: one entry all along
			if keeps && (len(es) != 1 || es[0].Rebuys == 0) {
				t.Fatalf("challenger %d: chair %d should rebuy in place: %+v", challenger, c, es)
			}
			for i, e := range es {
				if !keeps && e.Rebuys != 0 {
					t.Fatalf("challenger %d: chair %d's bot %d rebought: %+v", challenger, c, i, e)
				}
				if i < len(es)-1 && (e.Stack != 0 || e.Fault != nil || es[i+1].From != e.To+1 || es[i+1].Bought != BuyIn) {
					t.Fatalf("challenger %d: chair %d's bot %d stood up with %d chips (%v), next %+v", challenger, c, i, e.Stack, e.Fault, es[i+1])
				}
			}
		}
		if challenger == NoChallenger && len(per[0]) < 2 {
			t.Fatalf("with no challenger chair 0's bot was never replaced: %+v", per[0])
		}
		netsAddUp(t, res)
	}
	if _, err := NewTable(Config{Players: six(Random{}), ReplaceBusted: true, HandCap: 1}); err == nil {
		t.Fatal("a table that replaces the busted with no Replace")
	}
}

// With no challenger a bot in any chair that faults stands up and is
// replaced, chair 0's included, and the table plays on.
func TestNoChallengerFaultStandsUp(t *testing.T) {
	r := &replacements{bots: []sdk.Bot{Caller{}}}
	ps := six(Random{})
	ps[0] = &dies{name: "d", at: 5}
	res, err := Play(Config{Seed: 3, Players: ps, Challenger: NoChallenger, Replace: r.next, HandCap: 40})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 40 || res.Stopped != "cap" || len(res.Entries) != 7 || res.Entries[6].Chair != 0 || res.Entries[0].Fault == nil {
		t.Fatalf("%d hands (%s), %d entries", res.Hands, res.Stopped, len(res.Entries))
	}
	for _, e := range res.Entries {
		if e.Challenger {
			t.Fatalf("an entry marked the challenger's: %+v", e)
		}
	}
	netsAddUp(t, res)
}

// A bust replacement that faulted at load is stood up before the deal, as
// any faulted defender is: it plays no hand, and the next draw does.
func TestBustReplacementFaultedAtLoad(t *testing.T) {
	draws := []sdk.Bot{doa{}, Caller{}}
	next := func(k int) (sdk.Bot, error) {
		if k > len(draws) {
			return Caller{}, nil
		}
		return draws[k-1], nil
	}
	ps := six(Caller{})
	ps[2] = shoveOnce{}
	res, err := Play(Config{Seed: 7, Players: ps, Challenger: NoChallenger, Replace: next, ReplaceBusted: true, HandCap: 200})
	if err != nil {
		t.Fatal(err)
	}
	var dead, after *Entry
	for i := range res.Entries {
		e := &res.Entries[i]
		if _, ok := e.Player.(doa); ok && dead == nil {
			dead = e
		} else if dead != nil && after == nil && e.Chair == dead.Chair {
			after = e
		}
	}
	if dead == nil {
		t.Fatal("no seat went bust: the test covers nothing")
	}
	if dead.To >= dead.From || dead.Fault == nil || after == nil || after.Chair != dead.Chair || after.Player != (Caller{}) || after.To < after.From {
		t.Fatalf("the dead draw %+v, then %+v", dead, after)
	}
	netsAddUp(t, res)
}

// shoveOnce goes all in at every chance, so it goes bust early.
type shoveOnce struct{}

func (shoveOnce) Act(s sdk.State) sdk.Action {
	if s.Legal.CanRaise() {
		return sdk.Action{Kind: sdk.Raise, To: s.Legal.MaxTo}
	}
	return s.CheckOrCall()
}

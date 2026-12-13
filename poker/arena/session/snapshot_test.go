package session

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"reflect"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// played is a hand as both of two tables must have played it: its cards,
// moves and results (not Seated, which numbers a resumed table's entries
// afresh).
func played(h HandRecord) string {
	var holes []string
	for _, s := range h.Ring.Seats {
		holes = append(holes, fmt.Sprint(s.Hole))
	}
	return fmt.Sprintf("hand %d button %d net %v stacks %v off %v board %v holes %v log %+v",
		h.Hand, h.Button, h.Net, h.Stacks, h.Off, h.Ring.Board(), holes, h.Ring.Log)
}

// keep records each hand as played into to.
func keep(to *[]string) func(HandRecord) { return func(h HandRecord) { *to = append(*to, played(h)) } }

// roundTrip is s as it comes back from JSON, the way a saved table does.
func roundTrip(t *testing.T, s Snapshot) Snapshot {
	t.Helper()
	b, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	var back Snapshot
	if err := json.Unmarshal(b, &back); err != nil {
		t.Fatal(err)
	}
	return back
}

// wary plays Random, and fails the test if it is asked before it is armed:
// a resumed hand's moves so far must be played again, not asked again.
type wary struct {
	t     *testing.T
	armed *bool
}

func (w wary) Act(s sdk.State) sdk.Action {
	if !*w.armed {
		w.t.Fatalf("asked to act in hand %d before the table resumed", s.Hand)
	}
	return Random{}.Act(s)
}

// drive plays tb on until stop says to, or the table ends: Advance, and
// each move it waits for submitted as Caller would play it.
func drive(t *testing.T, tb *Table, stop func() bool) {
	t.Helper()
	for !tb.Done() && !stop() {
		if c, ok := tb.Waiting(); ok {
			h, k := tb.Hand()
			if err := tb.Submit(c, k, len(h.Log), Caller{}.Act(sdk.RingState(h, k, c, BigBlind, nil))); err != nil {
				t.Fatal(err)
			}
			continue
		}
		if err := tb.Advance(); err != nil {
			t.Fatal(err)
		}
	}
}

// entryNumbers is each chair's entry's numbers, for comparing two tables.
func entryNumbers(tb *Table) []string {
	var out []string
	for c := range tb.chair {
		e := tb.Seated(c)
		out = append(out, fmt.Sprintf("from %d to %d stack %d bought %d rebuys %d off %d net %d",
			e.From, e.To, e.Stack, e.Bought, e.Rebuys, e.Off, e.Net))
	}
	return out
}

// A table saved between hands and resumed with fresh players plays on as
// the table it was: the same cards, the same moves from each chair's Rand,
// the same numbers. Faults and replacements happen across the save too.
func TestResumeBetweenHandsPlaysOn(t *testing.T) {
	cfg := func(ps []sdk.Bot, on func(HandRecord)) Config {
		return Config{Seed: 42, Players: ps, Challenger: NoChallenger, HandCap: 300, OnHand: on,
			Replace: func(k int) (sdk.Bot, error) { return Random{}, nil }}
	}
	var whole, before, after []string
	players := func() []sdk.Bot {
		ps := six(Random{})
		ps[4] = &dies{name: "d", at: 40}  // stands up before hand 41: replacement 1, before the save
		ps[1] = &dies{name: "e", at: 150} // replacement 2, entry 7, after it: its Rand is that entry's
		return ps
	}
	all, err := NewTable(cfg(players(), keep(&whole)))
	if err != nil {
		t.Fatal(err)
	}
	drive(t, all, func() bool { return false })

	tb, _ := NewTable(cfg(players(), keep(&before)))
	drive(t, tb, func() bool { return tb.Result().Hands == 120 })
	s, err := tb.Snapshot()
	if err != nil {
		t.Fatal(err)
	}
	if s.Current != nil || s.Hands != 120 || s.Replaced != 1 || s.Entries != 7 || s.Deck != DeckVersion {
		t.Fatalf("snapshot after 120 hands: %+v", s)
	}
	fresh := six(Random{})
	fresh[1] = &dies{name: "e", at: 150}
	again, err := Resume(cfg(fresh, keep(&after)), roundTrip(t, s))
	if err != nil {
		t.Fatal(err)
	}
	drive(t, again, func() bool { return false })
	got := append(before, after...)
	if len(got) != 300 || !reflect.DeepEqual(got, whole) {
		for i := range min(len(got), len(whole)) {
			if got[i] != whole[i] {
				t.Fatalf("hand %d differs:\n%s\n%s", i+1, got[i], whole[i])
			}
		}
		t.Fatalf("%d hands, not %d", len(got), len(whole))
	}
	if a, b := entryNumbers(again), entryNumbers(all); !reflect.DeepEqual(a, b) {
		t.Fatalf("the chairs' numbers:\n%v\n%v", a, b)
	}
}

// A hand saved as it waits for a person comes back waiting for them: the
// same cards, moves, chair to act and legal moves, without asking anyone
// for the moves already played. From there the two tables play alike.
func TestResumeMidHand(t *testing.T) {
	armed := false
	cfg := func(ps []sdk.Bot, on func(HandRecord)) Config {
		return Config{Seed: 9, Players: ps, Challenger: NoChallenger, HandCap: 200, OnHand: on}
	}
	players := func(fresh bool) []sdk.Bot {
		ps := six(Random{})
		if fresh {
			ps = []sdk.Bot{wary{t, &armed}, wary{t, &armed}, nil, wary{t, &armed}, wary{t, &armed}, wary{t, &armed}}
		}
		ps[2] = &person{here: true}
		return ps
	}
	var a, b []string
	tb, _ := NewTable(cfg(players(false), keep(&a)))
	drive(t, tb, func() bool { // a decision after the flop, with moves before it
		c, ok := tb.Waiting()
		h, k := tb.Hand()
		return ok && c == 2 && k >= 5 && h.Round() >= 1 && len(h.Log) > 3
	})
	if _, ok := tb.Waiting(); !ok {
		t.Fatal("no decision after the flop in 200 hands")
	}
	s, err := tb.Snapshot()
	if err != nil {
		t.Fatal(err)
	}
	h, k := tb.Hand()
	if s.Current == nil || s.Current.Hand != k || len(s.Current.Actions) != len(h.Log) || s.Hands != k-1 {
		t.Fatalf("the snapshot's hand in progress: %+v", s.Current)
	}
	again, err := Resume(cfg(players(true), keep(&b)), roundTrip(t, s))
	if err != nil {
		t.Fatal(err)
	}
	h2, k2 := again.Hand()
	c2, ok := again.Waiting()
	if !ok || c2 != 2 || k2 != k || h2.ToAct() != h.ToAct() || !reflect.DeepEqual(h2.Legal(), h.Legal()) ||
		!reflect.DeepEqual(h2.Log, h.Log) || !reflect.DeepEqual(h2.Board(), h.Board()) || !reflect.DeepEqual(h2.Seats, h.Seats) || h2.Pot() != h.Pot() {
		t.Fatalf("resumed: hand %d waits for %d (%v), legal %+v; was hand %d, legal %+v", k2, c2, ok, h2.Legal(), k, h.Legal())
	}
	armed = true
	a = nil
	drive(t, tb, func() bool { return tb.Result().Hands == k+40 })
	drive(t, again, func() bool { return again.Result().Hands == k+40 })
	if len(a) != 41 || !reflect.DeepEqual(a, b) {
		t.Fatalf("after the save the tables played %d and %d hands, not alike", len(a), len(b))
	}
}

// A person facing a short all-in, after they had acted in the round, may
// call or fold but not raise: whether the betting reopened depends on the
// moves before, and a resumed hand knows it.
func TestResumeAtAShortAllIn(t *testing.T) {
	tb, _ := NewTable(Config{Seed: 4, Players: six(Caller{}), Challenger: NoChallenger, HandCap: 50})
	s, err := tb.Snapshot()
	if err != nil {
		t.Fatal(err)
	}
	b := s.Button
	utg, short := (b+3)%6, (b+4)%6
	s.Chairs[short].Stack = 150 // all-in for 150 over a 100 call: a raise of 50, short of a full one
	ps := make([]sdk.Bot, 6)
	for c := range ps {
		ps[c] = folder{}
	}
	ps[utg], ps[short] = &person{here: true}, shoveOnce{}
	cfg := Config{Players: ps, Challenger: NoChallenger, HandCap: 50}
	live, err := Resume(cfg, s)
	if err != nil {
		t.Fatal(err)
	}
	drive(t, live, func() bool { // UTG calls, the short stack shoves, the rest fold: back to UTG
		h, _ := live.Hand()
		c, ok := live.Waiting()
		return ok && c == utg && h != nil && len(h.Log) > 1
	})
	h, _ := live.Hand()
	l := h.Legal()
	if l.Wager || l.Call != 50 {
		t.Fatalf("after a short all-in UTG has %+v; log %+v", l, h.Log)
	}
	saved, _ := live.Snapshot()
	ps[utg] = &person{here: true}
	again, err := Resume(cfg, roundTrip(t, saved))
	if err != nil {
		t.Fatal(err)
	}
	h2, _ := again.Hand()
	if c, ok := again.Waiting(); !ok || c != utg || !reflect.DeepEqual(h2.Legal(), l) {
		t.Fatalf("resumed at the short all-in: waits for %d (%v), legal %+v, not %+v", c, ok, h2.Legal(), l)
	}
}

// folder folds when it can, and checks otherwise.
type folder struct{}

func (folder) Act(s sdk.State) sdk.Action { return s.CheckOrFold() }

// A hand in progress dealt under another DeckVersion is void: every chair
// has its chips as the hand began, the hand counts nowhere, and the next
// Advance deals that hand number afresh.
func TestResumeVoidsAChangedDeal(t *testing.T) {
	ps := six(Random{})
	ps[0] = &person{here: true}
	cfg := Config{Seed: 11, Players: ps, Challenger: NoChallenger, HandCap: 100}
	tb, _ := NewTable(cfg)
	drive(t, tb, func() bool {
		h, k := tb.Hand()
		_, ok := tb.Waiting()
		return ok && k >= 3 && len(h.Log) > 2
	})
	s, _ := tb.Snapshot()
	if s.Current == nil {
		t.Fatal("no hand in progress")
	}
	s.Deck = DeckVersion + 1
	again, err := Resume(cfg, roundTrip(t, s))
	if err != nil {
		t.Fatal(err)
	}
	if h, k := again.Hand(); h != nil || k != s.Hands || again.Result().Hands != s.Hands {
		t.Fatalf("after voiding: hand %d (%v), %d played; the snapshot had %d", k, h != nil, again.Result().Hands, s.Hands)
	}
	for c := range 6 {
		if e := again.Seated(c); e.Stack != s.Current.Stacks[c] || e.To != s.Chairs[c].To {
			t.Fatalf("chair %d after voiding: %+v; it began the hand with %d", c, e, s.Current.Stacks[c])
		}
	}
	if err := again.Advance(); err != nil {
		t.Fatal(err)
	}
	h, k := again.Hand()
	if k != s.Current.Hand {
		t.Fatalf("the hand dealt after voiding is %d, not %d", k, s.Current.Hand)
	}
	for c, st := range s.Current.Stacks {
		if got := h.Seats[c].Stack + h.Seats[c].Put; got != st {
			t.Fatalf("chair %d began the fresh hand with %d, not %d", c, got, st)
		}
	}
}

// A table that had ended resumes ended, and a resumed table's next
// replacement is the next one the table would have drawn.
func TestResumeEndedAndReplacements(t *testing.T) {
	tb, _ := NewTable(Config{Seed: 2, Players: six(Caller{}), Challenger: NoChallenger, HandCap: 3})
	drive(t, tb, func() bool { return false })
	s, _ := tb.Snapshot()
	if s.Stopped != StopCap {
		t.Fatalf("an ended table's snapshot: %+v", s)
	}
	again, err := Resume(Config{Players: six(Caller{}), Challenger: NoChallenger, HandCap: 3}, s)
	if err != nil || !again.Done() || again.Result().Stopped != StopCap {
		t.Fatalf("resumed an ended table: %v, done %v", err, again != nil && again.Done())
	}

	r := &replacements{bots: []sdk.Bot{Caller{}, Caller{}, Caller{}, Caller{}}}
	ps := six(Caller{})
	tb, _ = NewTable(Config{Seed: 2, Players: ps, Challenger: NoChallenger, HandCap: 20, Replace: r.next})
	drive(t, tb, func() bool { return tb.Result().Hands == 5 })
	s, _ = tb.Snapshot()
	s.Replaced = 2 // two drawn before the save
	ps = six(Caller{})
	ps[1] = &dies{name: "d", at: 7}
	again, err = Resume(Config{Players: ps, Challenger: NoChallenger, HandCap: 20, Replace: r.next}, s)
	if err != nil {
		t.Fatal(err)
	}
	drive(t, again, func() bool { return false })
	if !reflect.DeepEqual(r.asked, []int{3}) {
		t.Fatalf("the resumed table drew replacements %v, not [3]", r.asked)
	}
}

// Resume refuses a snapshot that is not a table of its chairs: one that
// would seat it wrongly or not play its hand in progress.
func TestResumeRefuses(t *testing.T) {
	ps := six(Random{})
	ps[0] = &person{here: true}
	cfg := Config{Seed: 11, Players: ps, Challenger: NoChallenger, HandCap: 100}
	tb, _ := NewTable(cfg)
	drive(t, tb, func() bool {
		h, k := tb.Hand()
		_, ok := tb.Waiting()
		return ok && k >= 3 && len(h.Log) > 1
	})
	good, _ := tb.Snapshot()
	if _, err := Resume(cfg, roundTrip(t, good)); err != nil {
		t.Fatal(err)
	}
	for name, bad := range map[string]func(*Snapshot){
		"a chair short":                      func(s *Snapshot) { s.Chairs = s.Chairs[:5] },
		"a chair's entry twice":              func(s *Snapshot) { s.Chairs[1].Entry = s.Chairs[0].Entry },
		"an entry not yet sat":               func(s *Snapshot) { s.Chairs[1].Entry = s.Entries },
		"a broken Rand":                      func(s *Snapshot) { s.Chairs[2].Rand = []byte("pcg") },
		"a button off the table":             func(s *Snapshot) { s.Button = 6 },
		"a chair sat after the hands played": func(s *Snapshot) { s.Chairs[1].From = s.Hands + 2 },
		"a chair that left before it sat":    func(s *Snapshot) { s.Chairs[1].From, s.Chairs[1].To = 2, 0 },
		"too many chips":                     func(s *Snapshot) { s.Chairs[3].Stack = Cap + 1; s.Current.Stacks[3] = Cap + 1 },
		"the hand's number":                  func(s *Snapshot) { s.Current.Hand++ },
		"the hand's stacks":                  func(s *Snapshot) { s.Current.Stacks[4]++ },
		"an illegal move":                    func(s *Snapshot) { s.Current.Actions[0] = ActionSnapshot{Kind: engine.ActBet, To: 1} },
		"a hand that is over": func(s *Snapshot) {
			for range 6 {
				s.Current.Actions = append(s.Current.Actions, ActionSnapshot{Kind: engine.ActFold})
			}
		},
	} {
		s := roundTrip(t, good)
		bad(&s)
		if _, err := Resume(cfg, s); err == nil {
			t.Errorf("%s: resumed", name)
		}
	}
}

// The deal's version names its cards: this digest of the cards of a
// table's first hundred hands changes only with DeckVersion.
func TestDeckVersion(t *testing.T) {
	h := sha256.New()
	for k := 1; k <= 100; k++ {
		for _, c := range Deck(1, k, 6) {
			h.Write([]byte{byte(c)})
		}
	}
	const want = "38d026be72577673934128718257a8b03ef3d8a6bd66a1f731ac3ea2e4fe2f19"
	if got := hex.EncodeToString(h.Sum(nil)); DeckVersion != 1 || got != want {
		t.Fatalf("DeckVersion %d deals cards with digest %s, not %s: a change to the deal bumps DeckVersion "+
			"(a saved hand in progress is then void) and updates this test", DeckVersion, got, want)
	}
}

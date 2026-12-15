package session

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// fakeClock is a session's clock that moves only when a test's bots move it.
type fakeClock struct {
	mu sync.Mutex
	t  time.Time
}

func newClock() *fakeClock { return &fakeClock{t: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)} }

func (c *fakeClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.t
}

func (c *fakeClock) add(d time.Duration) {
	c.mu.Lock()
	c.t = c.t.Add(d)
	c.mu.Unlock()
}

// ticking is a bot whose every decision takes d on the clock; started
// notes the clock when each hand's first decision of its came.
type ticking struct {
	sdk.Bot
	c       *fakeClock
	d       time.Duration
	started map[int]time.Time
}

func (b *ticking) Act(s sdk.State) sdk.Action {
	if _, ok := b.started[s.Hand]; !ok && b.started != nil {
		b.started[s.Hand] = b.c.Now()
	}
	b.c.add(b.d)
	return b.Bot.Act(s)
}

// Fault is the bot's, if it can have one.
func (b *ticking) Fault() *arena.Fault {
	if f, ok := b.Bot.(Faulter); ok {
		return f.Fault()
	}
	return nil
}

// calls is a Sink that keeps everything, in order, and checks that a
// record never counts hands the log has not had.
type calls struct {
	mu      sync.Mutex
	t       *testing.T
	order   []string
	plan    Plan
	records map[int][]TableRecord
	lines   map[int][]HandLine
	fail    error
}

func newCalls(t *testing.T) *calls {
	return &calls{t: t, records: map[int][]TableRecord{}, lines: map[int][]HandLine{}}
}

func (s *calls) Plan(p Plan) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.order, s.plan = append(s.order, "plan"), p
	return nil
}

func (s *calls) Hands(t int, ls []HandLine) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.lines[t] = append(s.lines[t], ls...)
	return s.fail
}

func (s *calls) Record(r TableRecord) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.order = append(s.order, "record")
	if n := len(s.lines[r.Table]); n != r.Hands {
		s.t.Errorf("table %d record %d counts %d hands, the log has %d", r.Table, r.Seq, r.Hands, n)
	}
	s.records[r.Table] = append(s.records[r.Table], r)
	return s.fail
}

func plan(t *testing.T, x int) Plan {
	t.Helper()
	ch, pool := testPool()
	p, err := NewPlan("s", 5, x, ch, pool)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

// seatTicking seats Random bots that take d a decision on c.
func seatTicking(c *fakeClock, d time.Duration) func(int, Entrant) (sdk.Bot, error) {
	return func(int, Entrant) (sdk.Bot, error) { return &ticking{Bot: Random{}, c: c, d: d}, nil }
}

// The plan goes to the sink before any record; every record carries its
// sha and the table's seed; seq counts up; the first record says loading
// and the last done.
func TestRunWritesThePlanFirst(t *testing.T) {
	p, c, s := plan(t, 3), newClock(), newCalls(t)
	p.HandCap = 40 // the tables share the clock: each moves it for all, so they stop at the cap
	recs, err := Run(context.Background(), p, Options{Seat: seatTicking(c, time.Millisecond), Sink: s, Clock: c})
	if err != nil {
		t.Fatal(err)
	}
	if s.order[0] != "plan" || !reflect.DeepEqual(s.plan, p) {
		t.Fatalf("first call %s", s.order[0])
	}
	for i, rs := range s.records {
		for j, r := range rs {
			if r.PlanSHA != p.SHA() || r.Seed != p.Table[i].Seed || r.Seq != j+1 || r.V != Version || r.Runner != RunnerVersion() {
				t.Fatalf("table %d record %d: %+v", i, j, r)
			}
		}
		if rs[0].State != "loading" || rs[len(rs)-1].State != "done" || !reflect.DeepEqual(rs[len(rs)-1], recs[i]) {
			t.Fatalf("table %d: first %s, last %s", i, rs[0].State, rs[len(rs)-1].State)
		}
	}
}

// The minute starts at hand 2, and the cut comes only between hands: no
// hand starts a minute or more after hand 2 was dealt, and the hand that
// does would be the next.
func TestRunCutsBetweenHandsAfterTheMinute(t *testing.T) {
	p, c, s := plan(t, 1), newClock(), newCalls(t)
	started := map[int]time.Time{}
	seat := func(_ int, e Entrant) (sdk.Bot, error) {
		b := &ticking{Bot: Random{}, c: c, d: 300 * time.Millisecond}
		if e.Name == p.Challenger.Name {
			b.started = started
		}
		return b, nil
	}
	recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: s, Clock: c})
	if err != nil {
		t.Fatal(err)
	}
	r := recs[0]
	clock0, _ := time.Parse(time.RFC3339Nano, r.Wall.Clock0)
	if r.Stop != "clock" || r.Hands < 10 || r.Wall.ElapsedMS < 60_000 || len(s.lines[0]) != r.Hands {
		t.Fatalf("stopped %s after %d hands, %d ms, %d lines", r.Stop, r.Hands, r.Wall.ElapsedMS, len(s.lines[0]))
	}
	for k, at := range started {
		if k > 1 && at.Sub(clock0) >= time.Minute {
			t.Fatalf("hand %d began %v after hand 2", k, at.Sub(clock0))
		}
	}
	mid := s.records[0][len(s.records[0])/2]
	if hz := float64(mid.Hands) / (float64(mid.Wall.ElapsedMS)/1000 + 1); mid.Wall.Hz < hz/2 || mid.Wall.Hz > hz*2 {
		t.Fatalf("%.2f Hz in the middle, about %.2f on average", mid.Wall.Hz, hz)
	}
	if len(s.records[0]) < 10 { // about one a second, at the end of a hand
		t.Fatalf("%d records in a minute", len(s.records[0]))
	}
	if s.records[0][1].State != "hand1" || s.records[0][len(s.records[0])-2].State != "running" {
		t.Fatalf("states %s, %s", s.records[0][1].State, s.records[0][len(s.records[0])-2].State)
	}
}

// Hand 1 is never cut and always counts: a first hand that runs past the
// session's deadline is played to its end, and the table stops after it.
func TestRunNeverCutsHandOne(t *testing.T) {
	p, c, s := plan(t, 1), newClock(), newCalls(t)
	recs, err := Run(context.Background(), p, Options{Seat: seatTicking(c, 20*time.Second), Sink: s, Clock: c})
	if err != nil {
		t.Fatal(err)
	}
	if r := recs[0]; r.Hands != 1 || r.Stop != "session_deadline" || r.Chal.Hands != 1 || len(s.lines[0]) != 1 {
		t.Fatalf("%+v", r)
	}
}

// A replacement's load is setup, not play, before hand 2 or after it: the
// minute stops while it loads, so a slow load doesn't eat into the table's
// play, and the record says how long the loads took.
func TestRunReplacementLoadIsNotPlay(t *testing.T) {
	for _, at := range []int{1, 3} {
		p, c, s := plan(t, 1), newClock(), newCalls(t)
		seats := 0
		seat := func(_ int, e Entrant) (sdk.Bot, error) {
			seats++
			var b sdk.Bot = Random{}
			switch {
			case seats == Seats+1: // the first replacement loads slowly
				c.add(7 * time.Second)
			case seats <= Seats && e.Name != p.Challenger.Name:
				b = &dies{name: e.Name, at: at}
			}
			return &ticking{Bot: b, c: c, d: 300 * time.Millisecond}, nil
		}
		recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: s, Clock: c})
		if err != nil {
			t.Fatal(err)
		}
		r := recs[0]
		clock0, _ := time.Parse(time.RFC3339Nano, r.Wall.Clock0)
		end, _ := time.Parse(time.RFC3339Nano, r.Wall.UpdatedAt)
		if seats <= Seats || r.Stop != "clock" || r.Wall.ReplaceMS < 7000 || end.Sub(clock0) < 67*time.Second ||
			r.Wall.ElapsedMS < 60_000 || r.Wall.ElapsedMS > end.Sub(clock0).Milliseconds()-7000 {
			t.Fatalf("faults in hand %d: %d seated, stopped %s; replace_ms %d, elapsed_ms %d, %v from clock0 to the end",
				at, seats, r.Stop, r.Wall.ReplaceMS, r.Wall.ElapsedMS, end.Sub(clock0))
		}
	}
}

// A table played again to the hands it recorded comes out the same: the
// hand log byte for byte, the record but for what depends on the clock
// (wall, seq), on the cap (hand_cap, plan_sha) and why it stopped.
func TestRunReplaysToTheRecordedHand(t *testing.T) {
	p := plan(t, 1)
	run := func(p Plan, tick time.Duration) (TableRecord, []byte) {
		c, dir := newClock(), Dir(t.TempDir())
		recs, err := Run(context.Background(), p, Options{Seat: seatTicking(c, tick), Sink: dir, Clock: c})
		if err != nil {
			t.Fatal(err)
		}
		b, err := os.ReadFile(filepath.Join(string(dir), "hands", "0.jsonl"))
		if err != nil {
			t.Fatal(err)
		}
		return recs[0], b
	}
	first, log1 := run(p, 200*time.Millisecond)
	p.HandCap = first.Hands
	again, log2 := run(p, 100*time.Millisecond) // a faster machine: every hand ends sooner
	if first.Stop != "clock" || again.Stop != "cap" || string(log1) == string(log2) {
		t.Fatalf("stopped %s then %s; logs alike with their wall_ms %v", first.Stop, again.Stop, string(log1) == string(log2))
	}
	if a, b := withoutWall(t, log1), withoutWall(t, log2); a != b {
		t.Fatalf("hand logs differ but for wall_ms:\n%s\n%s", a, b)
	}
	norm := func(r TableRecord) string {
		r.Wall, r.Seq, r.HandCap, r.PlanSHA, r.Stop = Wall{}, 0, 0, "", ""
		for i := range r.Entries {
			r.Entries[i].Wall = EntryWall{}
		}
		b, _ := json.Marshal(r)
		return string(b)
	}
	if norm(first) != norm(again) {
		t.Fatalf("records differ:\n%s\n%s", norm(first), norm(again))
	}
}

// withoutWall is a hand log with every line's wall_ms taken out, the rest
// of each line as it was written; it fails the test on a line without one.
func withoutWall(t *testing.T, log []byte) string {
	t.Helper()
	var out []string
	for _, l := range strings.Split(strings.TrimSuffix(string(log), "\n"), "\n") {
		i := strings.Index(l, `,"wall_ms":`)
		j := strings.LastIndex(l, "}")
		if i < 0 || j < i {
			t.Fatalf("a hand line without its wall_ms: %s", l)
		}
		out = append(out, l[:i]+l[j:])
	}
	return strings.Join(out, "\n")
}

// Each hand line says when its hand ended, from when hand 1 was dealt:
// after the challenger's first decision in it, and before its next hand's.
func TestRunHandLinesSayWhenEachHandEnded(t *testing.T) {
	p, c, s := plan(t, 1), newClock(), newCalls(t)
	started := map[int]time.Time{}
	seat := func(_ int, e Entrant) (sdk.Bot, error) {
		c.add(2 * time.Second) // each seat's load: before hand 1, and not in the lines' times
		b := &ticking{Bot: Random{}, c: c, d: 300 * time.Millisecond}
		if e.Name == p.Challenger.Name {
			b.started = started
		}
		return b, nil
	}
	recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: s, Clock: c})
	if err != nil {
		t.Fatal(err)
	}
	r, lines := recs[0], s.lines[0]
	hand1, _ := time.Parse(time.RFC3339Nano, r.Wall.Times.Hand1)
	ended, _ := time.Parse(time.RFC3339Nano, r.Wall.Times.Ended)
	if r.Hands < 10 || len(lines) != r.Hands || len(started) < 10 {
		t.Fatalf("%d hands, %d lines, the challenger decided in %d", r.Hands, len(lines), len(started))
	}
	for i, l := range lines {
		end := hand1.Add(time.Duration(l.WallMS) * time.Millisecond)
		if at, ok := started[l.Hand]; ok && !end.After(at) {
			t.Fatalf("hand %d ended at %d ms, not after its first decision at %v", l.Hand, l.WallMS, at.Sub(hand1))
		}
		if at, ok := started[l.Hand+1]; ok && end.After(at) {
			t.Fatalf("hand %d ended at %d ms, after hand %d's first decision at %v", l.Hand, l.WallMS, l.Hand+1, at.Sub(hand1))
		}
		if i > 0 && l.WallMS < lines[i-1].WallMS || end.After(ended) {
			t.Fatalf("hand %d at %d ms (the one before %d ms, the table ended %v)", l.Hand, l.WallMS, lines[max(i-1, 0)].WallMS, ended.Sub(hand1))
		}
	}
}

// A second session into the first one's directory fails before any table
// starts, and the first session's hand log is left as it was.
func TestRunRefusesAUsedDirectory(t *testing.T) {
	p, dir := plan(t, 1), Dir(t.TempDir())
	p.HandCap = 5
	c := newClock()
	if _, err := Run(context.Background(), p, Options{Seat: seatTicking(c, time.Millisecond), Sink: dir, Clock: c}); err != nil {
		t.Fatal(err)
	}
	log := filepath.Join(string(dir), "hands", "0.jsonl")
	before, err := os.ReadFile(log)
	if err != nil {
		t.Fatal(err)
	}
	seated := 0
	seat := func(int, Entrant) (sdk.Bot, error) { seated++; return nil, errors.New("seated") }
	if _, err := Run(context.Background(), p, Options{Seat: seat, Sink: dir, Clock: c}); err == nil || seated != 0 {
		t.Fatalf("second run: %v, %d seats asked for", err, seated)
	}
	if after, _ := os.ReadFile(log); string(after) != string(before) {
		t.Fatal("the first session's hand log changed")
	}
}

// Tables play at once: four tables of bots that each take real time take
// about as long as one, not four times as long.
func TestRunTablesInParallel(t *testing.T) {
	seat := func(int, Entrant) (sdk.Bot, error) { return slow{}, nil }
	took := func(x int) time.Duration {
		p := plan(t, x)
		p.HandCap = 25
		start := time.Now()
		recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: newCalls(t)})
		if err != nil || recs[x-1].Hands != 25 {
			t.Fatalf("%v, %+v", err, recs[x-1])
		}
		return time.Since(start)
	}
	one, four := took(1), took(4)
	if four > 2*one+200*time.Millisecond {
		t.Fatalf("one table %v, four %v", one, four)
	}
}

// slow takes a millisecond of real time a decision.
type slow struct{}

func (slow) Act(s sdk.State) sdk.Action {
	time.Sleep(time.Millisecond)
	return s.CheckOrCall()
}

// A challenger that stops for good ends its own table, whose hands count;
// the other tables play on.
func TestRunFaultEndsOnlyItsTable(t *testing.T) {
	p, c, s := plan(t, 3), newClock(), newCalls(t)
	p.HandCap = 40
	seat := func(tb int, e Entrant) (sdk.Bot, error) {
		if tb == 1 && e.Name == p.Challenger.Name {
			return &ticking{Bot: &dies{name: "c", at: 5}, c: c, d: time.Millisecond}, nil
		}
		return &ticking{Bot: Random{}, c: c, d: time.Millisecond}, nil
	}
	recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: s, Clock: c})
	if err != nil {
		t.Fatal(err)
	}
	if r := recs[1]; r.Stop != "fault" || r.Hands != 5 || r.Chal.Hands != 5 {
		t.Fatalf("table 1: %s after %d hands (%d counted)", r.Stop, r.Hands, r.Chal.Hands)
	}
	for _, i := range []int{0, 2} {
		if recs[i].Stop != "cap" || recs[i].Hands != 40 {
			t.Fatalf("table %d: %s after %d hands", i, recs[i].Stop, recs[i].Hands)
		}
	}
	var ch EntryRecord
	for _, e := range recs[1].Entries {
		if e.Challenger {
			ch = e
		}
	}
	if ch.Fault == "" || ch.Name != p.Challenger.Name || ch.Module != p.Challenger.Module {
		t.Fatalf("challenger entry %+v", ch)
	}
}

// A seat the host cannot start fails its table, which says why; the sink
// failing stops the session with its error.
func TestRunFailures(t *testing.T) {
	p, c := plan(t, 2), newClock()
	seat := func(tb int, e Entrant) (sdk.Bot, error) {
		if tb == 0 {
			return nil, errors.New("no host")
		}
		return &ticking{Bot: Random{}, c: c, d: time.Millisecond}, nil
	}
	p.HandCap = 40
	recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: newCalls(t), Clock: c})
	if err != nil || recs[0].State != "failed" || recs[0].Stop != "error" || recs[0].Error == "" || recs[1].State != "done" {
		t.Fatalf("%v: %+v / %+v", err, recs[0], recs[1])
	}
	s := newCalls(t)
	s.fail = errors.New("disk full")
	if _, err := Run(context.Background(), p, Options{Seat: seatTicking(c, time.Second), Sink: s, Clock: c}); err == nil {
		t.Fatal("the sink failed and Run did not say so")
	}
}

// closing is a bot that logs when it is closed, as a sandbox frees its
// memory; it passes on the bot's fault.
type closing struct {
	sdk.Bot
	id  int
	log *[]string
}

func (b *closing) Close() error { *b.log = append(*b.log, fmt.Sprint("close ", b.id)); return nil }
func (b *closing) Fault() *arena.Fault {
	if f, ok := b.Bot.(Faulter); ok {
		return f.Fault()
	}
	return nil
}

// doa is a bot that has faulted before it plays a hand.
type doa struct{}

func (doa) Act(s sdk.State) sdk.Action { return s.CheckOrFold() }
func (doa) Fault() *arena.Fault        { return &arena.Fault{Kind: arena.FaultTrap, Detail: "doa"} }

// A bot that stands up is closed before its replacement starts, and so is
// a replacement that faulted before playing a hand: a chair never holds
// two bots' sandboxes at once.
func TestRunRetiresBeforeReplacing(t *testing.T) {
	p, c, s := plan(t, 1), newClock(), newCalls(t)
	var log []string
	seats := 0
	seat := func(_ int, e Entrant) (sdk.Bot, error) {
		seats++
		var b sdk.Bot = Random{}
		switch {
		case seats == Seats+1: // the first replacement is dead on arrival
			b = doa{}
		case seats <= Seats && e.Name != p.Challenger.Name:
			b = &dies{name: e.Name, at: 2}
		}
		log = append(log, fmt.Sprint("start ", seats))
		return &closing{Bot: &ticking{Bot: b, c: c, d: time.Millisecond}, id: seats, log: &log}, nil
	}
	if _, err := Run(context.Background(), p, Options{Seat: seat, Sink: s, Clock: c}); err != nil {
		t.Fatal(err)
	}
	if seats < Seats+2 {
		t.Fatalf("%d seated: no replacement after the dead one", seats)
	}
	at := map[string]int{}
	for i, l := range log {
		if _, ok := at[l]; !ok {
			at[l] = i
		}
	}
	// Every bot that stood up (all but the last in each chair) was closed
	// before the next bot started.
	for k := Seats + 1; k <= seats; k++ {
		closed := 0
		for id := 1; id < k; id++ {
			if i, ok := at[fmt.Sprint("close ", id)]; ok && i < at[fmt.Sprint("start ", k)] {
				closed++
			}
		}
		if want := k - Seats; closed < want {
			t.Fatalf("bot %d started with only %d bots closed before it, not %d: %v", k, closed, want, log)
		}
	}
}

// openPlan is an open session with the test pool.
func openPlan(t *testing.T) Plan {
	t.Helper()
	ch, pool := testPool()
	p, err := OpenPlan("s", 5, ch, pool, 0)
	if err != nil {
		t.Fatal(err)
	}
	return p
}

// Run plays a fixed plan; an open plan's tables are played by number.
// Loading is the record a table's runner writes first, and with Loaded
// the runner goes on from it: its records start at seq 2.
func TestLoadingIsTheRunnersFirstRecord(t *testing.T) {
	for _, p := range []Plan{openPlan(t), plan(t, 3)} {
		c, s := newClock(), newCalls(t)
		o := Options{Seat: seatTicking(c, time.Millisecond), Sink: s, Clock: c, Deadline: c.Now().Add(5 * time.Second)}
		if _, err := RunTables(context.Background(), p, []int{2}, o); err != nil {
			t.Fatal(err)
		}
		own, made := s.records[2][0], Loading(p, 2, time.Time{}, c.Now())
		own.Wall, made.Wall = Wall{}, Wall{}
		if !reflect.DeepEqual(own, made) {
			t.Fatalf("runner's\n%+v\nLoading's\n%+v", own, made)
		}
		c, s = newClock(), newCalls(t)
		o.Clock, o.Sink, o.Seat, o.Loaded, o.Deadline = c, s, seatTicking(c, time.Millisecond), c.Now(), c.Now().Add(5*time.Second)
		if _, err := RunTables(context.Background(), p, []int{2}, o); err != nil {
			t.Fatal(err)
		}
		for i, r := range s.records[2] {
			if r.Seq != i+2 {
				t.Fatalf("with Loaded, record %d has seq %d", i, r.Seq)
			}
		}
	}
}

// Every record carries the table's times so far, each set once and never
// changed: when its task started, its loading record, its bots ready (the
// caller's), its hand 1 dealt and its end, in that order (none before the one
// it follows); and its hand 1's end (clock0) after its deal. A caller that writes no Loading record has
// the runner's first record as its loading time, and no times it was not
// told.
func TestEveryRecordCarriesTheTablesTimes(t *testing.T) {
	at := func(s string) time.Time {
		v, err := time.Parse(time.RFC3339Nano, s)
		if err != nil {
			t.Fatalf("time %q: %v", s, err)
		}
		return v
	}
	for _, told := range []bool{true, false} {
		p, c, s := openPlan(t), newClock(), newCalls(t)
		o := Options{Seat: seatTicking(c, 40*time.Millisecond), Sink: s, Clock: c, Deadline: c.Now().Add(20 * time.Second)}
		up := c.Now()
		if told {
			c.add(2 * time.Second)
			o.Up, o.Loaded = up, c.Now()
			c.add(30 * time.Second)
			o.Ready = c.Now()
			o.Deadline = c.Now().Add(20 * time.Second)
		}
		if _, err := RunTables(context.Background(), p, []int{4}, o); err != nil {
			t.Fatal(err)
		}
		recs := s.records[4]
		var was Times
		for i, r := range recs {
			now := r.Wall.Times
			for _, f := range [][2]string{{was.Up, now.Up}, {was.Loading, now.Loading}, {was.Ready, now.Ready}, {was.Hand1, now.Hand1}} {
				if f[0] != "" && f[0] != f[1] {
					t.Fatalf("told %v: record %d changed a time: %+v after %+v", told, r.Seq, now, was)
				}
			}
			if (now.Ended != "") != (i == len(recs)-1) {
				t.Fatalf("told %v: record %d (of %d) ended %q", told, r.Seq, len(recs), now.Ended)
			}
			was = now
		}
		first, last := recs[0].Wall.Times, recs[len(recs)-1]
		if told {
			if first.Up != stamp(up) || first.Loading != stamp(o.Loaded) || first.Ready != stamp(o.Ready) || first.Hand1 == "" {
				t.Fatalf("told: first record's times %+v", first)
			}
		} else if first.Up != "" || first.Ready != "" || first.Loading != recs[0].Wall.UpdatedAt || first.Hand1 != "" {
			t.Fatalf("not told: first record's times %+v (made %s)", first, recs[0].Wall.UpdatedAt)
		}
		lt := last.Wall.Times
		if last.Hands == 0 || lt.Ended != last.Wall.UpdatedAt || last.Wall.Clock0 == "" {
			t.Fatalf("told %v: last record %d hands, times %+v, clock0 %q", told, last.Hands, lt, last.Wall.Clock0)
		}
		order := []string{lt.Loading, lt.Hand1, last.Wall.Clock0, lt.Ended}
		if told {
			order = []string{lt.Up, lt.Loading, lt.Ready, lt.Hand1, last.Wall.Clock0, lt.Ended}
		}
		for i := 1; i < len(order); i++ {
			if at(order[i-1]).After(at(order[i])) {
				t.Fatalf("told %v: times out of order: %v", told, order)
			}
		}
	}
}

func TestRunRefusesAnOpenPlan(t *testing.T) {
	c := newClock()
	if _, err := Run(context.Background(), openPlan(t), Options{Seat: seatTicking(c, time.Millisecond), Sink: newCalls(t), Clock: c}); err == nil {
		t.Fatal("an open plan was run")
	}
}

// RunTables plays the tables asked for and no others, writes no plan, and
// with an open plan plays until its Deadline: no hand cap, no minute.
func TestRunTablesPlaysTheTablesAskedFor(t *testing.T) {
	p, c, s := openPlan(t), newClock(), newCalls(t)
	until := c.Now().Add(90 * time.Second)
	recs, err := RunTables(context.Background(), p, []int{7, 3}, Options{Seat: seatTicking(c, 50*time.Millisecond), Sink: s, Clock: c, Deadline: until})
	if err != nil {
		t.Fatal(err)
	}
	if len(s.order) == 0 || s.order[0] == "plan" || len(recs) != 2 || len(s.records) != 2 {
		t.Fatalf("calls %v, %d records", s.order[:1], len(recs))
	}
	for i, n := range []int{7, 3} {
		r := recs[i]
		if r.Table != n || r.Seed != TableSeed(p.Seed, n) || r.Stop != "deadline" || r.HandCap != 0 || r.PlanSHA != p.SHA() {
			t.Fatalf("table %d: %+v", n, r)
		}
		if end, _ := time.Parse(time.RFC3339Nano, r.Wall.UpdatedAt); end.Before(until) {
			t.Fatalf("table %d stopped at %v, before its deadline %v", n, end, until)
		}
	}
	fixed := plan(t, 4)
	recs, err = RunTables(context.Background(), fixed, []int{2}, Options{Seat: seatTicking(c, time.Millisecond), Sink: newCalls(t), Clock: c})
	if err != nil || recs[0].Seed != fixed.Table[2].Seed || recs[0].Stop != "cap" && recs[0].Stop != "clock" && recs[0].Stop != "session_deadline" {
		t.Fatalf("fixed plan's table 2: %+v, %v", recs, err)
	}
	for _, n := range [][]int{{4}, {-1}, {1, 1}} {
		if _, err := RunTables(context.Background(), fixed, n, Options{Seat: seatTicking(c, time.Millisecond), Sink: newCalls(t), Clock: c}); err == nil {
			t.Errorf("tables %v of a plan of 4 were played", n)
		}
	}
}

// Once Stop says the session is stopped, every table stops after its hand
// in play; Stop is asked at most once every StopEvery, however many tables.
func TestRunStopsWhenTold(t *testing.T) {
	p, c, s := openPlan(t), newClock(), newCalls(t)
	start := c.Now()
	var mu sync.Mutex
	asked := 0
	stop := func() bool {
		mu.Lock()
		defer mu.Unlock()
		asked++
		return c.Now().Sub(start) >= 30*time.Second
	}
	recs, err := RunTables(context.Background(), p, []int{0, 1, 2}, Options{Seat: seatTicking(c, 50*time.Millisecond), Sink: s, Clock: c, Stop: stop,
		Deadline: start.Add(time.Hour)})
	if err != nil {
		t.Fatal(err)
	}
	var end time.Time
	played := 0
	for _, r := range recs {
		// The tables share the clock, so one may play past 30 s while
		// another has yet to deal: that one deals nothing (told before
		// hand 1), or stops after hand 1 if it was dealt.
		if r.Stop != "stopped" {
			t.Fatalf("table %d: stopped %q after %d hands", r.Table, r.Stop, r.Hands)
		}
		played += r.Hands
		if e, _ := time.Parse(time.RFC3339Nano, r.Wall.UpdatedAt); e.After(end) {
			end = e
		}
	}
	if most := int(end.Sub(start)/StopEvery) + 1; asked > most || asked < most/2 {
		t.Fatalf("Stop asked %d times in %v; at most %d", asked, end.Sub(start), most)
	}
	if played < 10 { // 30 s of 50 ms decisions on one clock: about 600 decisions, ~30 hands
		t.Fatalf("%d hands in all before the stop", played)
	}
	if end.Sub(start) > 40*time.Second {
		t.Fatalf("stopped %v after the start, told at 30 s", end.Sub(start))
	}
}

// With EndOnOutgrowth a seat that outgrows its memory ends its table, and
// its record says which entry outgrew it and what memory it had.
func TestRunEndsATableOnOutgrowth(t *testing.T) {
	p, c, s := plan(t, 1), newClock(), newCalls(t)
	doomed := false // one defender outgrows its memory in hand 3
	seat := func(_ int, e Entrant) (sdk.Bot, error) {
		var b sdk.Bot = Random{}
		if e.Name != p.Challenger.Name && !doomed {
			doomed, b = true, &dies{name: e.Name, at: 3, kind: arena.FaultMemory}
		}
		return &ticking{Bot: b, c: c, d: time.Millisecond}, nil
	}
	recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: s, Clock: c, EndOnOutgrowth: true})
	if err != nil {
		t.Fatal(err)
	}
	r, outgrew := recs[0], 0
	for _, e := range r.Entries {
		if e.Outgrew {
			outgrew++
		}
	}
	if r.Stop != "outgrowth" || r.Hands != 3 || outgrew != 1 || len(r.Entries) != Seats {
		t.Fatalf("stopped %q after %d hands, %d outgrew, %d entries", r.Stop, r.Hands, outgrew, len(r.Entries))
	}
}

// An open plan's tables need a Deadline: nothing else of the plan's ends them.
func TestRunTablesOpenNeedsADeadline(t *testing.T) {
	c := newClock()
	if _, err := RunTables(context.Background(), openPlan(t), []int{0}, Options{Seat: seatTicking(c, time.Millisecond), Sink: newCalls(t), Clock: c,
		Stop: func() bool { return false }}); err == nil {
		t.Fatal("an open plan's table ran with no deadline")
	}
}

// A table the caller has stopped before hand 1, its Deadline passed or Stop
// saying yes, whether before its seats load or while they load, deals
// nothing: its record says done, 0 hands, and why.
func TestRunTablesStoppedBeforeHandOneDealsNothing(t *testing.T) {
	for name, tc := range map[string]struct {
		stopAt time.Duration // Stop says yes from this time
		until  time.Duration // the Deadline
		load   time.Duration // each seat's load
		want   string
	}{
		"stopped already":        {0, time.Hour, 0, "stopped"},
		"deadline passed":        {time.Hour, -time.Second, 0, "deadline"},
		"stopped while loading":  {time.Second, time.Hour, time.Second, "stopped"},
		"deadline while loading": {time.Hour, 3 * time.Second, time.Second, "deadline"},
	} {
		p, c, s := openPlan(t), newClock(), newCalls(t)
		start, seated := c.Now(), 0
		seat := func(_ int, _ Entrant) (sdk.Bot, error) {
			seated++
			c.add(tc.load)
			return &ticking{Bot: Random{}, c: c, d: time.Millisecond}, nil
		}
		stop := func() bool { return c.Now().Sub(start) >= tc.stopAt }
		recs, err := RunTables(context.Background(), p, []int{0}, Options{Seat: seat, Sink: s, Clock: c, Stop: stop, Deadline: start.Add(tc.until)})
		if err != nil {
			t.Fatal(err)
		}
		r := recs[0]
		if r.Stop != tc.want || r.Hands != 0 || r.State != "done" || len(s.lines[0]) != 0 {
			t.Fatalf("%s: stopped %q after %d hands, state %s", name, r.Stop, r.Hands, r.State)
		}
		if loads := map[bool]int{true: Seats, false: 0}[tc.load > 0]; seated != loads { // stopped before loading: nothing loads
			t.Fatalf("%s: %d seats loaded", name, seated)
		}
		for _, x := range s.records[0] {
			if x.State == "hand1" {
				t.Fatalf("%s: announced hand 1", name)
			}
		}
	}
}

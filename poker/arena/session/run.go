package session

import (
	"context"
	"errors"
	"fmt"
	"io"
	"math"
	"sync"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Clock is the time a session runs by: the wall clock, or a test's.
type Clock interface{ Now() time.Time }

type wall struct{}

func (wall) Now() time.Time { return time.Now() }

// Options are how a session runs.
type Options struct {
	// Seat starts entrant e for a seat at table t. A bot that cannot load
	// should come back with a Fault (Seat does), not an error: an error is
	// the host's, and fails the table.
	Seat func(t int, e Entrant) (sdk.Bot, error)
	Sink Sink
	// Clock is the wall clock if nil. Every is how often a table writes
	// its record while it plays: 1 s if zero.
	Clock Clock
	Every time.Duration
	// Stop, if set, is asked whether the session has been told to stop
	// (a stop marker): at most once every StopEvery for all the tables
	// together, between hands. Once it says yes every table stops after
	// its hand in play, stop reason "stopped".
	Stop func() bool
	// Deadline, if not zero, is when every table stops (between hands),
	// stop reason "deadline": the latest the session's caller lets its
	// tables run, whatever the plan's own times.
	Deadline time.Time
	// EndOnOutgrowth: a seat that outgrows its memory (a memory fault) ends
	// its table after that hand, stop reason "outgrowth", rather than
	// standing up for a replacement (Config.EndOnOutgrowth): the session
	// replays the table with the seat's memory raised.
	EndOnOutgrowth bool
	// Loaded, if not zero, is when a Loading record (seq 1) was written
	// for every table, so each table's own records go on from seq 2.
	Loaded time.Time
	// Up is when the caller's process started, and Ready when it had
	// fetched and loaded the tables' bots: each record's Wall.Times says
	// them (zero: not said).
	Up, Ready time.Time
}

// Loading is table t's first record, state loading, as its runner writes
// it before it seats anyone: for a caller to write before it fetches the
// table's bots (then Options.Loaded, now), so the session hears of the
// table while that runs. up is when the caller's process started (Options.Up).
func Loading(p Plan, t int, up, now time.Time) TableRecord {
	tp := p.Draw(t)
	if p.Tables > 0 {
		tp = p.Table[t]
	}
	return TableRecord{V: Version, Session: p.Session, Table: t, Seq: 1, PlanSHA: p.SHA(), Runner: RunnerVersion(),
		Seed: tp.Seed, HandCap: p.HandCap, State: "loading", Entries: []EntryRecord{},
		Wall: Wall{UpdatedAt: stamp(now), Times: Times{Up: stamp(up), Loading: stamp(now)}}}
}

// StopEvery is how often Options.Stop is asked.
const StopEvery = 2 * time.Second

// Reporter is a bot whose sandbox reports on it, as arena.Bot does.
type Reporter interface{ Report() arena.Report }

// Run plays a session: it writes the plan, then plays every table at once,
// one goroutine each, to its hand cap, its minute of play from hand 2, the
// session's deadline (launch + setup + table + grace seconds), the
// Options' Deadline and Stop, or ctx's end, each checked only between
// hands. Every table writes its record
// when it starts loading, when it deals hand 1, while it plays, and when it
// ends. The answer is each table's last record, in table order; an error
// is the sink's or the plan's, and every table has stopped by then.
func Run(ctx context.Context, p Plan, o Options) ([]TableRecord, error) {
	if err := p.Check(); err != nil {
		return nil, err
	}
	if p.Tables == 0 {
		return nil, fmt.Errorf("session: an open plan's tables are played by number (RunTables)")
	}
	if err := o.Sink.Plan(p); err != nil {
		return nil, err
	}
	return play(ctx, p, p.Table, o)
}

// RunTables plays the tables numbered n of a session whose plan was
// written elsewhere (one run among several playing a session's tables): a
// fixed plan's tables by number, an open plan's drawn by DrawTable. It
// does not write the plan. An open plan's tables need Options.Deadline:
// they have no hand cap or minute, and Stop alone is a read that can
// fail. As Run, otherwise; and a table the caller has stopped (Deadline
// passed, Stop said yes) before it deals hand 1 deals nothing.
func RunTables(ctx context.Context, p Plan, n []int, o Options) ([]TableRecord, error) {
	if err := p.Check(); err != nil {
		return nil, err
	}
	if p.Tables == 0 && o.Deadline.IsZero() {
		return nil, fmt.Errorf("session: an open plan's tables need a Deadline: nothing else of the plan's stops them")
	}
	tps, seen := make([]TablePlan, len(n)), map[int]bool{}
	for i, t := range n {
		switch {
		case t < 0 || p.Tables > 0 && t >= p.Tables:
			return nil, fmt.Errorf("session: no table %d in a plan of %d", t, p.Tables)
		case seen[t]:
			return nil, fmt.Errorf("session: table %d asked for twice", t)
		case p.Tables > 0:
			tps[i] = p.Table[t]
		default:
			tps[i] = p.Draw(t)
		}
		seen[t] = true
	}
	return play(ctx, p, tps, o)
}

// play plays the tables tps of the plan p at once, one goroutine each.
func play(ctx context.Context, p Plan, tps []TablePlan, o Options) ([]TableRecord, error) {
	if o.Clock == nil {
		o.Clock = wall{}
	}
	if o.Every == 0 {
		o.Every = time.Second
	}
	sha := p.SHA()
	start := o.Clock.Now()
	var deadline time.Time
	if p.Seconds > 0 {
		deadline = start.Add(time.Duration(p.Setup+p.Seconds+p.Grace) * time.Second)
	}
	stop := &poll{ask: o.Stop, clock: o.Clock}
	out, errs := make([]TableRecord, len(tps)), make([]error, len(tps))
	var wg sync.WaitGroup
	for i, tp := range tps {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r := &runner{p: p, tp: tp, o: o, sha: sha, ctx: ctx, deadline: deadline, stopped: stop}
			out[i], errs[i] = r.run()
		}()
	}
	wg.Wait()
	return out, errors.Join(errs...)
}

// poll is Options.Stop asked for all of a run's tables: at most once
// every StopEvery, and yes for good once it has said yes.
type poll struct {
	ask   func() bool
	clock Clock
	mu    sync.Mutex
	at    time.Time
	yes   bool
}

func (s *poll) stop() bool {
	if s.ask == nil {
		return false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if now := s.clock.Now(); !s.yes && (s.at.IsZero() || now.Sub(s.at) >= StopEvery) {
		s.at, s.yes = now, s.ask()
	}
	return s.yes
}

// runner is one table of a session.
type runner struct {
	p        Plan
	tp       TablePlan
	o        Options
	sha      string
	ctx      context.Context
	deadline time.Time // the plan's own: launch + setup + table + grace; zero for none
	stopped  *poll

	seated   []Entrant // each entry's entrant, in the order it sat down
	bots     []sdk.Bot
	t        *Table
	tally    tally
	lines    []HandLine // played, not yet in the sink
	seq      int
	rec      TableRecord
	loadMS   int64
	hand1    time.Time     // when hand 1 was dealt (Times.Hand1): the hand lines' WallMS count from it
	clock0   time.Time     // when hand 1 ended: the minute of play from hand 2 starts
	paused   time.Duration // replacements' loads since clock0: not play
	replaced time.Duration // every replacement's load
	stop     string        // why Stop stopped the table
	times    Times
	written  time.Time
	recent   []mark // hands and when, the last 5 s
	err      error  // the sink's
}

type mark struct {
	at    time.Time
	hands int
}

func (r *runner) run() (TableRecord, error) {
	defer func() {
		for _, b := range r.bots {
			if c, ok := b.(io.Closer); ok {
				c.Close()
			}
		}
	}()
	r.rec = TableRecord{V: Version, Session: r.p.Session, Table: r.tp.Table, PlanSHA: r.sha, Runner: RunnerVersion(),
		Seed: r.tp.Seed, HandCap: r.p.HandCap, State: "loading", Entries: []EntryRecord{}}
	r.times = Times{Up: stamp(r.o.Up), Loading: stamp(r.o.Loaded), Ready: stamp(r.o.Ready)}
	if !r.o.Loaded.IsZero() {
		r.seq = 1 // Loading's, already written
	} else {
		r.write(false)
	}
	if stop := r.told(r.o.Clock.Now()); stop != "" { // stopped before it started: load nothing
		return r.end(stop)
	}
	start := r.o.Clock.Now()
	players := make([]sdk.Bot, len(r.tp.Seats))
	for c, e := range r.tp.Seats {
		ent := r.p.Challenger
		if e >= 0 {
			ent = r.p.Pool[e]
		}
		b, err := r.seat(ent)
		if err != nil {
			return r.fail(err)
		}
		players[c] = b
	}
	seated := r.o.Clock.Now()
	r.loadMS = seated.Sub(start).Milliseconds()
	if stop := r.told(r.o.Clock.Now()); stop != "" { // stopped while it loaded: deal nothing
		return r.end(stop)
	}
	r.rec.State, r.times.Hand1, r.hand1 = "hand1", stamp(seated), seated
	r.write(false)
	hands := r.p.HandCap
	if hands == 0 {
		hands = math.MaxInt
	}
	t, err := NewTable(Config{Seed: r.tp.Seed, Players: players, Challenger: r.tp.Challenger(), HandCap: hands,
		Replace: r.replace, Retire: retire, Stop: r.cut, OnHand: r.hand, EndOnOutgrowth: r.o.EndOnOutgrowth})
	if err != nil {
		return r.fail(err)
	}
	r.t = t
	for !t.Done() && r.err == nil {
		if err := t.Advance(); err != nil {
			return r.fail(err)
		}
	}
	if r.err != nil {
		return r.rec, r.err
	}
	r.rec.State, r.rec.Stop = "done", t.Result().Stopped
	if r.rec.Stop == "stop" {
		r.rec.Stop = r.stop
	}
	r.write(true)
	return r.rec, r.err
}

// end ends a table that dealt no hand, the session's caller having
// stopped it.
func (r *runner) end(stop string) (TableRecord, error) {
	r.rec.State, r.rec.Stop = "done", stop
	r.write(true)
	return r.rec, r.err
}

// retire closes a bot that stood up, so that its sandbox's memory is
// freed before its replacement starts: a table holds one bot's memory per
// chair, as the job's memory budget counts (Tables). Its report stays.
func retire(b sdk.Bot) {
	if c, ok := b.(io.Closer); ok {
		c.Close()
	}
}

// seat starts e and keeps it as the next entry's entrant.
func (r *runner) seat(e Entrant) (sdk.Bot, error) {
	b, err := r.o.Seat(r.tp.Table, e)
	if err != nil {
		return nil, fmt.Errorf("session: table %d: seating %s: %w", r.tp.Table, e.Name, err)
	}
	r.seated, r.bots = append(r.seated, e), append(r.bots, b)
	return b, nil
}

// replace seats the k-th replacement. The minute stops while it loads:
// loading is setup wherever it comes, and the minute is for play.
func (r *runner) replace(k int) (sdk.Bot, error) {
	start := r.o.Clock.Now()
	b, err := r.seat(r.p.Pool[Draw(r.tp.Seed, k, len(r.p.Pool))])
	took := r.o.Clock.Now().Sub(start)
	r.replaced += took
	if !r.clock0.IsZero() {
		r.paused += took
	}
	return b, err
}

// playedFor is the table's play since hand 1 ended: the minute so far.
func (r *runner) playedFor(now time.Time) time.Duration { return now.Sub(r.clock0) - r.paused }

// cut is the table's Stop: asked before every hand after the first. The
// table's minute of play from hand 2 starts as hand 1 ends, and stops
// while a replacement loads (see replace).
func (r *runner) cut(played int) bool {
	now := r.o.Clock.Now()
	if played == 1 {
		r.clock0 = now
		r.rec.State = "running"
	}
	switch {
	case r.err != nil:
		r.stop = StopError
	case r.ctx.Err() != nil:
		r.stop = StopHost
	case !r.deadline.IsZero() && !now.Before(r.deadline):
		r.stop = StopSessionDeadline
	case r.p.Seconds > 0 && r.playedFor(now) >= time.Duration(r.p.Seconds)*time.Second:
		r.stop = StopClock
	default:
		r.stop = r.told(now)
		return r.stop != ""
	}
	return true
}

// told is why the session's caller has stopped the table (Options.Deadline,
// then Options.Stop), or "". It is asked before hand 1 as well as between
// hands: a table that loads after either has said stop deals nothing.
func (r *runner) told(now time.Time) string {
	switch {
	case !r.o.Deadline.IsZero() && !now.Before(r.o.Deadline):
		return StopDeadline
	case r.stopped.stop():
		return StopStopped
	}
	return ""
}

// hand takes a finished hand into the sums and the log, and writes the
// record if it is time.
func (r *runner) hand(h HandRecord) {
	c := r.tp.Challenger()
	r.tally.add(h.Net[c])
	now := r.o.Clock.Now()
	l := handLine(r.p.Session, r.tp.Table, h, func(e int) string { return r.seated[e].Name })
	l.WallMS = now.Sub(r.hand1).Milliseconds()
	r.lines = append(r.lines, l)
	if h.Hand == 1 || now.Sub(r.written) >= r.o.Every {
		r.write(false)
	}
}

// fail ends the table on an error that is not the sink's.
func (r *runner) fail(err error) (TableRecord, error) {
	r.rec.State, r.rec.Stop, r.rec.Error = "failed", StopError, err.Error()
	r.write(true)
	return r.rec, r.err
}

// write brings the record up to date and gives the sink the hands played
// since the last write, then the record. After a sink error nothing more
// is written, and the table stops at the next hand.
func (r *runner) write(last bool) {
	if r.err != nil {
		return
	}
	now := r.o.Clock.Now()
	r.seq++
	r.rec.Seq = r.seq
	if r.times.Loading == "" { // the first record is the loading one
		r.times.Loading = stamp(now)
	}
	if last {
		r.times.Ended = stamp(now)
	}
	r.rec.Wall = Wall{LoadMS: r.loadMS, ReplaceMS: r.replaced.Milliseconds(), UpdatedAt: stamp(now), Times: r.times}
	if !r.clock0.IsZero() {
		r.rec.Wall.Clock0 = r.clock0.UTC().Format(time.RFC3339Nano)
		r.rec.Wall.ElapsedMS = r.playedFor(now).Milliseconds()
	}
	if r.t != nil {
		res := r.t.Result()
		r.rec.Hands = res.Hands
		r.recent = append(r.recent, mark{now, res.Hands})
		for len(r.recent) > 1 && now.Sub(r.recent[1].at) >= 5*time.Second { // keep one mark from 5 s ago or more
			r.recent = r.recent[1:]
		}
		if first := r.recent[0]; now.After(first.at) {
			r.rec.Wall.Hz = float64(res.Hands-first.hands) / now.Sub(first.at).Seconds()
		}
		r.rec.Entries = r.rec.Entries[:0]
		for i, e := range res.Entries {
			r.rec.Entries = append(r.rec.Entries, r.entry(i, e, last))
			if e.Challenger {
				r.rec.Chal = r.tally.sums(e)
			}
		}
	}
	if err := r.o.Sink.Hands(r.tp.Table, r.lines); err != nil {
		r.err = err
		return
	}
	r.lines = r.lines[:0]
	if err := r.o.Sink.Record(r.rec); err != nil {
		r.err = err
	}
	r.written = now
}

// entry is entry i of the table, with its sandbox's report if it has one.
func (r *runner) entry(i int, e Entry, last bool) EntryRecord {
	x := EntryRecord{Chair: e.Chair, Name: r.seated[i].Name, Module: r.seated[i].Module, Data: r.seated[i].Data, Challenger: e.Challenger,
		From: e.From, To: e.To, Stack: e.Stack, Bought: e.Bought, Rebuys: e.Rebuys, Off: e.Off, Net: e.Net}
	if e.Fault != nil {
		x.Fault, x.FaultWall, x.Outgrew = e.Fault.String(), e.Fault.Kind == arena.FaultDeadline, e.Fault.Kind == arena.FaultMemory
	}
	rep, ok := e.Player.(Reporter)
	if !ok {
		return x
	}
	a := rep.Report()
	x.Decisions, x.Played, x.Illegal, x.Errors = a.Decisions, a.Played, a.Illegal, a.Errors
	x.StartFuel, x.Fuel, x.MaxFuel, x.Memory, x.FirstError = a.StartFuel, a.Fuel, a.MaxDecisionFuel, a.MemoryBytes, a.FirstError
	x.Wall = EntryWall{StartMS: a.StartTime.Milliseconds(), DecisionMS: a.DecisionTime.Milliseconds(), ReadMS: a.ReadTime.Milliseconds()}
	if last {
		x.Output = string(a.Output)
	}
	if x.Fault == "" && a.Fault != nil { // stopped in the last hand: it would stand up after it
		x.Fault, x.FaultWall, x.Outgrew = a.Fault.String(), a.Fault.Kind == arena.FaultDeadline, a.Fault.Kind == arena.FaultMemory
	}
	return x
}

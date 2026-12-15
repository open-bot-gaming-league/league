package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// fish is a beginner bot to play against: its name, its Go package (built
// here, from poker/arena) or .wasm file, and the folder its data is in
// under -fish-data ("" if it reads none).
type fish struct{ name, path, data string }

// beginners are the five beginner fish, the bots a session's defenders
// are drawn from (deploy/cloudrun/session-pool.json), built from their
// source in this repository.
var beginners = []fish{
	{"Bass", "../engine/sdk/rules/example", ""},
	{"Piranha", "../engine/sdk/bots/piranha", "piranha"},
	{"Sturgeon", "../engine/sdk/cfr6/bot", "sturgeon"},
	{"Archerfish", "guests/archerfish", ""},
	{"Stickleback", "../engine/sdk/bots/stickleback/cmd/stickleback", ""},
}

// you is the bot's name at the table.
const you = "You"

// ring plays the bot in path (its data in data, "" for none) as a
// session plays it: the challenger at a six-seat table of up to hands
// hands or seconds of play (0: no clock), under a ring seat's limits,
// the beginner fish in the other five chairs (session.NewPlan and
// session.Run, the code a league session runs). A fish that does not
// start here (Piranha's and Sturgeon's data are a download) is left out,
// and its chairs drawn from the others, with repeats, which it says: with
// all five, each sits once. It prints what the sandbox saw of
// the bot, and refuses it, with an error, if it stopped (a fault) or any
// of its decisions was played for it (an illegal move or an error).
// tryClock is the table's clock: nil, the wall clock; a test's otherwise.
var tryClock session.Clock

// beside is the memory a seat of seat bytes leaves a bot whose data is in
// dir ("" for none), the seat holding its memory and its data together: 0
// if its data fills the seat. try works it out itself, not from the
// session package, so that it builds against the session code a released
// league runs.
func beside(dir string, seat uint64) (uint64, error) {
	var n uint64
	if dir != "" {
		data := os.DirFS(dir)
		err := fs.WalkDir(data, ".", func(name string, d fs.DirEntry, err error) error {
			if err != nil || d.IsDir() {
				return err
			}
			info, err := fs.Stat(data, name) // a file's own size, through a link
			if err != nil {
				return err
			}
			n += uint64(info.Size())
			return nil
		})
		if err != nil {
			return 0, fmt.Errorf("the size of %s: %w", dir, err)
		}
	}
	if n >= seat {
		return 0, nil
	}
	return seat - n, nil
}

func ring(w io.Writer, path, data, fishData string, hands, seconds int, seed uint64) error {
	if hands < 1 {
		return fmt.Errorf("-hands %d", hands)
	}
	mine, err := session.Load(you, path, data)
	if err != nil {
		return err
	}
	mods := map[string]*session.Module{you: mine}
	var pool []session.Entrant
	for _, f := range beginners {
		dir := ""
		if f.data != "" {
			if dir = filepath.Join(fishData, f.data); fishData == "" || !isDir(dir) {
				fmt.Fprintf(w, "%s is left out: it needs its data, a folder %s/ in -fish-data\n", f.name, f.data)
				continue
			}
		}
		m, err := session.Load(f.name, f.path, dir)
		if err != nil {
			return fmt.Errorf("%w (run try from poker/arena)", err)
		}
		if why := starts(m); why != "" {
			fmt.Fprintf(w, "%s is left out: it does not start here: %s\n", f.name, why)
			continue
		}
		mods[f.name] = m
		pool = append(pool, m.Entrant)
	}
	if len(pool) == 0 {
		return errors.New("no beginner fish starts here: nothing to play against")
	}
	if len(pool) < len(beginners) {
		fmt.Fprintf(w, "not the beginner field: %d of the %d fish play here, their chairs drawn from them with repeats\n", len(pool), len(beginners))
	}
	p, err := session.NewPlan("try", seed, 1, mine.Entrant, pool)
	if err != nil {
		return err
	}
	p.HandCap, p.Seconds = hands, seconds
	var names []string
	for _, e := range p.Table[0].Seats {
		if e < 0 {
			names = append(names, you)
		} else {
			names = append(names, pool[e].Name)
		}
	}
	l := session.Limits().Filled()
	memory, err := beside(data, l.MemoryBytes)
	if err != nil {
		return err
	}
	clock := "no clock"
	if seconds > 0 {
		clock = fmt.Sprintf("or %d s of play", seconds)
	}
	fmt.Fprintf(w, "%s (sha256 %.12s), a six-seat table of up to %d hands (%s), seed %d\n", path, mine.Module, hands, clock, seed)
	fmt.Fprintf(w, "chairs: %s\n", strings.Join(names, ", "))
	fmt.Fprintf(w, "limits: %d MiB memory and data together (%d MiB memory beside your data); %.3g fuel a decision, banked, at most %.3g in one; %v a decision; load %.3g fuel, %v\n\n",
		l.MemoryBytes>>20, memory>>20, float64(l.FuelPerDecision), float64(l.DecisionFuel), l.DecisionTimeout, float64(l.StartFuel), l.StartTimeout)
	seat := func(_ int, e session.Entrant) (sdk.Bot, error) { return mods[e.Name].Start() }
	recs, err := session.Run(context.Background(), p, session.Options{Seat: seat, Sink: discard{}, Clock: tryClock})
	if err != nil {
		return err
	}
	rec := recs[0]
	res, err := session.Merge(p, recs)
	if err != nil {
		return err
	}
	fmt.Fprintf(w, "%d hands (stopped: %s), %+.1f ± %.1f bb/100\n", rec.Hands, rec.Stop, res.BB100, res.SE)
	if rec.Stop == session.StopClock {
		fmt.Fprintf(w, "  the clock stopped the table before -hands %d: the hands played depend on this machine's speed, so a rerun can differ; -clock 0 plays them all\n", hands)
	}
	var me *session.EntryRecord
	for i, e := range rec.Entries {
		if e.Challenger {
			me = &rec.Entries[i]
			continue
		}
		line := fmt.Sprintf("  %-12s chair %d, %d hands", e.Name, e.Chair, max(0, e.To-e.From+1))
		if e.Fault != "" {
			line += ", stood up: " + e.Fault
		}
		fmt.Fprintln(w, line)
	}
	if me == nil {
		return fmt.Errorf("the table has no record of your bot (%s)", rec.Error)
	}
	perDecision := uint64(0)
	if me.Decisions > 0 {
		perDecision = me.Fuel / uint64(me.Decisions)
	}
	fmt.Fprintf(w, "your bot: %d decisions; fuel %.3g a decision (most %.3g), load %.3g in %d ms; memory %d MiB of %d\n",
		me.Decisions, float64(perDecision), float64(me.MaxFuel), float64(me.StartFuel), me.Wall.StartMS, me.Memory>>20, memory>>20)
	if me.Output != "" {
		fmt.Fprintf(w, "\nthe start of its output:\n%s\n", me.Output[:min(len(me.Output), outputShown)])
	}
	switch {
	case me.Fault != "":
		return refused(w, "STOPPED: "+me.Fault)
	case me.Illegal+me.Errors > 0:
		return refused(w, fmt.Sprintf("%d of %d decisions played for it (%d illegal, %d errors); first: %s",
			me.Illegal+me.Errors, me.Decisions, me.Illegal, me.Errors, me.FirstError))
	case rec.State == "failed":
		return fmt.Errorf("the table failed: %s", rec.Error)
	}
	fmt.Fprintln(w, "\nok: no fault, no decision played for it")
	return nil
}

// refused prints why the bot is refused and returns it as the error.
func refused(w io.Writer, why string) error {
	fmt.Fprintf(w, "\nREFUSED: %s\n", why)
	return errors.New("refused: " + why)
}

// starts is why m's bot does not start (a fault as it loads), or "".
func starts(m *session.Module) string {
	b, err := m.Start()
	if err != nil {
		return err.Error()
	}
	defer b.Close()
	if f := b.Report().Fault; f != nil {
		return f.Detail
	}
	return ""
}

func isDir(dir string) bool {
	info, err := os.Stat(dir)
	return err == nil && info.IsDir()
}

// discard is a session.Sink that keeps nothing: Run returns the records.
type discard struct{}

func (discard) Plan(session.Plan) error             { return nil }
func (discard) Hands(int, []session.HandLine) error { return nil }
func (discard) Record(session.TableRecord) error    { return nil }

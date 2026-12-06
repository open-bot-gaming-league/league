// Command session plays a session on this machine: one challenger at X
// six-seat tables at once, five defenders each drawn from a pool, and
// writes the plan, each table's records and hand log, and the merged
// result into a directory as it goes, printing the tables' hands and Hz.
//
//	go run ./session/cmd/session -x 8 -challenger Mine=path/to/bot
//
// A bot is Name=path or Name=path@datadir: path is a ring module's .wasm
// file or a Go bot's package directory (built here). Without -bot the pool
// is the four tgen animals and the neural player, whose weights are the
// directory in $OBGL_PILOT1_DATA. Run it from poker/arena.
package main

import (
	"context"
	"crypto/rand"
	"encoding/binary"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

type bots []string

func (b *bots) String() string     { return strings.Join(*b, " ") }
func (b *bots) Set(v string) error { *b = append(*b, v); return nil }

// defaultPool is the pool without -bot: the four animals and the neural
// player, named as the ring table names them.
func defaultPool() ([]string, error) {
	pool := []string{"Badger=guests/tgen@guests/tgen/animals/badger", "Jaguar=guests/tgen@guests/tgen/animals/jaguar",
		"Anglerfish=guests/tgen@guests/tgen/animals/anglerfish", "Cheetah=guests/tgen@guests/tgen/animals/cheetah"}
	data := os.Getenv("OBGL_PILOT1_DATA")
	if data == "" {
		return nil, fmt.Errorf("session: the default pool needs the neural player's weights: set OBGL_PILOT1_DATA, or give -bot")
	}
	return append(pool, "Orca=guests/pilot1@"+data), nil
}

func main() {
	x := flag.Int("x", 8, "tables at once")
	seed := flag.Uint64("seed", 0, "the session's seed; 0 draws one")
	id := flag.String("id", "", "the session's id; empty makes one from the time")
	out := flag.String("out", "", "the directory to write; empty is sessions/<id>")
	challenger := flag.String("challenger", "", "the bot the session is for: Name=path or Name=path@datadir")
	owner := flag.String("owner", "", "the account the session is for, as the league names it (github:<id>)")
	hands := flag.Int("hands", 0, "each table's hand cap; 0 is the plan's, its share of the session's hands")
	var pool bots
	flag.Var(&pool, "bot", "a bot in the defenders' pool, Name=path or Name=path@datadir (repeat it)")
	flag.Parse()
	if err := run(*x, *seed, *id, *out, *challenger, *owner, *hands, pool); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(x int, seed uint64, id, out, challenger, owner string, hands int, specs []string) error {
	if challenger == "" {
		return fmt.Errorf("session: -challenger is required")
	}
	if len(specs) == 0 {
		var err error
		if specs, err = defaultPool(); err != nil {
			return err
		}
	}
	for seed == 0 {
		var b [8]byte
		if _, err := rand.Read(b[:]); err != nil {
			return err
		}
		seed = binary.BigEndian.Uint64(b[:])
	}
	if id == "" {
		id = "local-" + time.Now().Format("20060102-150405")
	}
	if out == "" {
		out = filepath.Join("sessions", id)
	}
	mods := map[string]*session.Module{}
	var ch session.Entrant
	var pool []session.Entrant
	for i, spec := range append([]string{challenger}, specs...) {
		m, err := session.LoadModule(spec)
		if err != nil {
			return err
		}
		if mods[m.Name] != nil {
			return fmt.Errorf("session: two bots named %s", m.Name)
		}
		mods[m.Name] = m
		if i == 0 {
			ch = m.Entrant
		} else {
			pool = append(pool, m.Entrant)
		}
	}
	p, err := session.NewPlan(id, seed, x, ch, pool)
	if err != nil {
		return err
	}
	p.Owner = owner
	if hands < 0 {
		return fmt.Errorf("session: -hands %d", hands)
	} else if hands > 0 {
		p.HandCap = hands
	}
	fmt.Printf("session %s, seed %d: %d tables of up to %d hands, %s against %d bots; plan %.12s; writing %s\n",
		id, seed, x, p.HandCap, ch.Name, len(pool), p.SHA(), out)
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	sink := &progress{Sink: session.Dir(out), last: map[int]session.TableRecord{}}
	done := make(chan struct{})
	go sink.print(done, time.Now())
	seat := func(_ int, e session.Entrant) (sdk.Bot, error) { return mods[e.Name].Start() }
	recs, err := session.Run(ctx, p, session.Options{Seat: seat, Sink: sink})
	close(done)
	if err != nil {
		return err
	}
	m, err := session.Merge(p, recs)
	if err != nil {
		return err
	}
	if err := session.Dir(out).Result(m); err != nil {
		return err
	}
	for _, r := range recs {
		fmt.Printf("table %d  %6d hands  %-16s  net %+10.2f bb  %6.0f Hz", r.Table, r.Hands, r.Stop,
			float64(r.Chal.Net)/session.BigBlind, r.Wall.Hz)
		if r.Error != "" {
			fmt.Printf("  %s", r.Error)
		}
		fmt.Println()
	}
	fmt.Printf("%s: %d hands, %+.2f ± %.2f bb/100, net %+.2f bb; %d Hz\n", ch.Name, m.Hands, m.BB100, m.SE, m.NetBB, int(m.Hz))
	return nil
}

// progress is the sink, which also keeps each table's newest record to
// print while the session runs.
type progress struct {
	session.Sink
	mu   sync.Mutex
	last map[int]session.TableRecord
}

func (p *progress) Record(r session.TableRecord) error {
	p.mu.Lock()
	p.last[r.Table] = r
	p.mu.Unlock()
	return p.Sink.Record(r)
}

// print prints every 2 s: the hands so far, and each table's Hz.
func (p *progress) print(done <-chan struct{}, start time.Time) {
	tick := time.NewTicker(2 * time.Second)
	defer tick.Stop()
	for {
		select {
		case <-done:
			return
		case <-tick.C:
		}
		p.mu.Lock()
		var ts []int
		for t := range p.last {
			ts = append(ts, t)
		}
		sort.Ints(ts)
		hands, hz, parts := 0, 0.0, []string{}
		for _, t := range ts {
			r := p.last[t]
			hands, hz = hands+r.Hands, hz+r.Wall.Hz
			parts = append(parts, fmt.Sprintf("%.0f", r.Wall.Hz))
		}
		p.mu.Unlock()
		fmt.Printf("%4.0fs  %7d hands  %6.0f Hz  [%s]\n", time.Since(start).Seconds(), hands, hz, strings.Join(parts, " "))
	}
}

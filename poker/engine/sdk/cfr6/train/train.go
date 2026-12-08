// Package train is cfr-6's trainer: external-sampling MCCFR over real
// engine.RingHands, keyed by cfr6.Abstract, the same code the bot plays
// with. It is never built into the bot.
package train

import (
	"fmt"
	"math"
	"math/rand/v2"
	"runtime"
	"sync"
	"sync/atomic"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6"
)

// Config is a training run's settings.
type Config struct {
	Seats    int     // 6
	SB, BB   int     // chips: 50/100
	MinStack float64 // per-seat stack range in big blinds, drawn uniformly each hand
	MaxStack float64
	Capacity int // table slots, a power of two; infosets past ~70% of it are refused
	Workers  int
	Seed     uint64
	// Linear CFR: every DiscountEvery iterations until LinearUntil, every
	// regret and sum is multiplied by t/(t+1) (t = discounts so far).
	DiscountEvery, LinearUntil int64
	// Pruning: after PruneAfter iterations, on PruneShare of the
	// traversals, the traverser skips actions whose regret is below
	// PruneFloor (big blinds).
	PruneAfter int64
	PruneShare float64
	PruneFloor float32
	// LimpProb is the chance that a seat able to limp (preflop, nobody has
	// raised) limps: a chance event, not a choice, so the strategy itself
	// never limps but learns to play the pots other players limp.
	LimpProb float64
}

func DefaultConfig() Config {
	return Config{Seats: 6, SB: 50, BB: 100, MinStack: 40, MaxStack: 400, Capacity: 1 << 25,
		Workers: runtime.GOMAXPROCS(0), Seed: 1, DiscountEvery: 1_000_000, LinearUntil: 40_000_000,
		PruneAfter: 20_000_000, PruneShare: 0.95, PruneFloor: -300, LimpProb: 0.3}
}

// Table is the trainer's store: open addressing on the infoset key, three
// regrets and three strategy sums per infoset. Workers share it without
// locks; every read and write of a shared value is atomic, so concurrent
// updates are never lost. A worker may still read an infoset's regrets
// while another worker is updating them (Hogwild-style), which changes the
// result only within the noise of sampling.
type Table struct {
	keys   []uint64
	regret floats
	sum    floats
	visits []atomic.Uint32
	mask   uint64
	used   atomic.Int64
	full   atomic.Int64 // inserts refused
}

func NewTable(capacity int) *Table {
	if capacity&(capacity-1) != 0 {
		panic("train: capacity must be a power of two")
	}
	return &Table{keys: make([]uint64, capacity), regret: make(floats, capacity*cfr6.NumActions),
		sum: make(floats, capacity*cfr6.NumActions), visits: make([]atomic.Uint32, capacity), mask: uint64(capacity - 1)}
}

// Slot finds key's slot, inserting it; -1 when the table is too full.
func (t *Table) Slot(key uint64) int {
	for i, probe := key&t.mask, 0; probe < 64; i, probe = (i+1)&t.mask, probe+1 {
		k := atomic.LoadUint64(&t.keys[i])
		if k == key {
			return int(i)
		}
		if k == 0 {
			if t.used.Load() > int64(t.mask)*7/10 {
				t.full.Add(1)
				return -1
			}
			if atomic.CompareAndSwapUint64(&t.keys[i], 0, key) {
				t.used.Add(1)
				return int(i)
			}
			if atomic.LoadUint64(&t.keys[i]) == key {
				return int(i)
			}
		}
	}
	t.full.Add(1)
	return -1
}

// Used is the number of infosets stored.
func (t *Table) Used() int64 { return t.used.Load() }

// Refused counts inserts the table turned away.
func (t *Table) Refused() int64 { return t.full.Load() }

// Bytes is the table's memory.
func (t *Table) Bytes() int64 { return int64(len(t.keys)) * (8 + 4 + 8*cfr6.NumActions) }

// floats holds float32 values as their bits, read and written atomically.
type floats []atomic.Uint32

func (f floats) load(i int) float32 { return math.Float32frombits(f[i].Load()) }

func (f floats) add(i int, d float32) {
	for {
		old := f[i].Load()
		if f[i].CompareAndSwap(old, math.Float32bits(math.Float32frombits(old)+d)) {
			return
		}
	}
}

// row reads one infoset's values.
func (f floats) row(slot int) (r [cfr6.NumActions]float32) {
	for a := range r {
		r[a] = f.load(slot*cfr6.NumActions + a)
	}
	return
}

// current is regret matching over the allowed actions.
func current(r [cfr6.NumActions]float32, allowed [cfr6.NumActions]bool) (p [cfr6.NumActions]float64) {
	total, n := 0.0, 0
	for a := range p {
		if allowed[a] {
			n++
			if r[a] > 0 {
				total += float64(r[a])
			}
		}
	}
	for a := range p {
		if !allowed[a] {
			continue
		}
		if total > 0 {
			p[a] = math.Max(float64(r[a]), 0) / total
		} else {
			p[a] = 1 / float64(n)
		}
	}
	return
}

// Trainer runs iterations.
type Trainer struct {
	Cfg   Config
	T     *Table
	iters atomic.Int64
	disc  int64
}

func New(cfg Config) *Trainer { return &Trainer{Cfg: cfg, T: NewTable(cfg.Capacity)} }

// Iterations done.
func (tr *Trainer) Iterations() int64 { return tr.iters.Load() }

// Run does n more iterations on cfg.Workers goroutines, stopping between
// batches for the linear-CFR discount.
func (tr *Trainer) Run(n int64) {
	end := tr.iters.Load() + n
	for tr.iters.Load() < end {
		batch := end - tr.iters.Load()
		if tr.Cfg.DiscountEvery > 0 && tr.iters.Load() < tr.Cfg.LinearUntil {
			next := (tr.iters.Load()/tr.Cfg.DiscountEvery + 1) * tr.Cfg.DiscountEvery
			batch = min(batch, next-tr.iters.Load())
		}
		tr.batch(batch)
		if tr.Cfg.DiscountEvery > 0 && tr.iters.Load() <= tr.Cfg.LinearUntil && tr.iters.Load()%tr.Cfg.DiscountEvery == 0 {
			tr.disc++
			tr.scale(float32(tr.disc) / float32(tr.disc+1))
		}
	}
}

func (tr *Trainer) scale(f float32) {
	parallel(tr.Cfg.Workers, len(tr.T.regret), func(lo, hi int) {
		for i := lo; i < hi; i++ {
			// No worker runs during a discount; the atomics keep the race
			// detector's view of the table consistent.
			tr.T.regret[i].Store(math.Float32bits(tr.T.regret.load(i) * f))
			tr.T.sum[i].Store(math.Float32bits(tr.T.sum.load(i) * f))
		}
	})
}

func parallel(workers, n int, f func(lo, hi int)) {
	var wg sync.WaitGroup
	for w := 0; w < workers; w++ {
		lo, hi := n*w/workers, n*(w+1)/workers
		wg.Add(1)
		go func() { defer wg.Done(); f(lo, hi) }()
	}
	wg.Wait()
}

func (tr *Trainer) batch(n int64) {
	var next atomic.Int64
	next.Store(tr.iters.Load())
	end := next.Load() + n
	var wg sync.WaitGroup
	for w := 0; w < tr.Cfg.Workers; w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				it := next.Add(1) - 1
				if it >= end {
					return
				}
				wk := worker{tr: tr, rng: rand.New(rand.NewPCG(tr.Cfg.Seed, uint64(it)))}
				wk.iteration(it)
			}
		}()
	}
	wg.Wait()
	tr.iters.Store(end)
}

type worker struct {
	tr     *Trainer
	rng    *rand.Rand
	boards [6]*cfr6.Board // by board length: one per street of this deal
	board  [5]sdk.Card
	prune  bool
}

// iteration deals one hand and traverses it for one traverser.
func (w *worker) iteration(it int64) {
	cfg := &w.tr.Cfg
	n := cfg.Seats
	deck := w.rng.Perm(52)
	cards := make([]engine.Card, engine.RingCards(n))
	for i := range cards {
		cards[i] = engine.Card(deck[i])
	}
	copy(w.board[:], cards[2*n:])
	w.boards = [6]*cfr6.Board{}
	stacks := make([]int, n)
	for i := range stacks {
		bb := cfg.MinStack + w.rng.Float64()*(cfg.MaxStack-cfg.MinStack)
		stacks[i] = int(bb * float64(cfg.BB))
	}
	h, err := engine.NewRingHand(stacks, w.rng.IntN(n), cfg.SB, cfg.BB, cards)
	if err != nil {
		panic(err)
	}
	w.prune = it >= cfg.PruneAfter && w.rng.Float64() < cfg.PruneShare
	w.walk(h, int(it%int64(n)))
}

func (w *worker) hs(hole [2]sdk.Card, board []sdk.Card) float64 {
	b := w.boards[len(board)]
	if b == nil {
		b = cfr6.NewBoard(board)
		w.boards[len(board)] = b
	}
	return b.HS(hole)
}

// walk returns the traverser p's result from h on, in big blinds.
func (w *worker) walk(h *engine.RingHand, p int) float64 {
	cfg := &w.tr.Cfg
	if h.Over() {
		return float64(h.Won()[p]-h.Seats[p].Put) / float64(cfg.BB)
	}
	seat := h.ToAct()
	s := sdk.RingState(h, 1, seat, cfg.BB, nil)
	in := cfr6.Abstract(&s, w.hs)
	if cfg.LimpProb > 0 && in.LimpSpot(&s) && w.rng.Float64() < cfg.LimpProb {
		if err := sdk.PlayRing(h, sdk.Action{Kind: sdk.Call}); err != nil {
			panic(err)
		}
		return w.walk(h, p)
	}
	allowed := in.Allowed(&s)
	slot := w.tr.T.Slot(in.Key())
	if slot < 0 {
		panic(fmt.Sprintf("train: table full at %d infosets", w.tr.T.Used()))
	}
	T := w.tr.T
	r := T.regret.row(slot)
	sigma := current(r, allowed)
	if seat != p {
		for a := range sigma {
			if sigma[a] != 0 {
				T.sum.add(slot*cfr6.NumActions+a, float32(sigma[a]))
			}
		}
		a := sample(sigma, w.rng.Float64())
		if err := sdk.PlayRing(h, cfr6.Move(&s, &in, a)); err != nil {
			panic(err)
		}
		return w.walk(h, p)
	}
	T.visits[slot].Add(1)
	var v [cfr6.NumActions]float64
	explored := allowed
	if w.prune {
		for a := range explored {
			if explored[a] && r[a] < cfg.PruneFloor {
				explored[a] = false
			}
		}
	}
	util := 0.0
	for a := range v {
		if !explored[a] {
			continue
		}
		h2 := h.Clone()
		if err := sdk.PlayRing(h2, cfr6.Move(&s, &in, a)); err != nil {
			panic(err)
		}
		v[a] = w.walk(h2, p)
		util += sigma[a] * v[a]
	}
	for a := range v {
		if explored[a] {
			T.regret.add(slot*cfr6.NumActions+a, float32(v[a]-util))
		}
	}
	return util
}

func sample(p [cfr6.NumActions]float64, u float64) int {
	last := 0
	for a, x := range p {
		if x > 0 {
			last = a
			if u < x {
				return a
			}
			u -= x
		}
	}
	return last
}

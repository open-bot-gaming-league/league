package cfr6

import (
	"encoding/binary"
	"hash/fnv"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The abstraction: what the strategy remembers of a state. One function,
// Key, serves the trainer and the bot, so the two can never disagree about
// which infoset a state belongs to.

// Abstract actions. Every infoset has the same three; an action the
// state does not allow (a fold when nothing is faced, a raise past the
// cap or when no raise is legal) is masked by Allowed.
const (
	F = iota // fold
	C        // check or call
	R        // bet or raise, sized by the rules in act.go
	NumActions
)

// Raise caps: aggressive actions per betting round (a bet counts).
const (
	PreflopCap   = 4 // open, 3-bet, 4-bet, all-in
	HeadsUpCap   = 3 // postflop, two seats able to bet: bet, raise, re-raise (all-in)
	MultiwayCap  = 2 // postflop, three or more: bet, raise
	deepStackBBs = 100
)

// Info is the abstract view of a decision: the key's fields, kept apart so
// that tests and the trainer's statistics can read them.
type Info struct {
	Round  sdk.Round
	Seq    []byte // abstract actions this round (preflop: the whole preflop), seat order
	Raises int    // abstract raises in Seq
	Cap    int    // the raise cap of this round
	// Preflop
	Limpers int  // calls of the big blind before the first raise (in Seq too; sizing reads it)
	Hand169 int  // starting-hand class, 0..168
	Deep    bool // effective stack above deepStackBBs
	// Postflop
	K      int // seats able to bet at the round's start
	Aggr   int // last preflop raiser: 0 hero, 1 acts before hero, 2 after, 3 nobody
	SPR    int // 0: <1, 1: 1-3, 2: 3-8, 3: >8
	Bucket int // hand bucket (buckets.go)
	// OffTree is set when the real history left the abstract game and was
	// mapped back onto it (a limp, a raise past the cap).
	OffTree bool
}

// Key is the infoset's 64-bit name.
func (in *Info) Key() uint64 {
	h := fnv.New64a()
	var b [16]byte
	b[0] = byte(in.Round)
	b[1] = byte(in.Hand169)
	if in.Deep {
		b[2] = 1
	}
	b[3], b[4], b[5] = byte(in.K), byte(in.Aggr), byte(in.SPR)
	binary.LittleEndian.PutUint16(b[6:], uint16(in.Bucket))
	h.Write(b[:8])
	h.Write(in.Seq)
	if k := h.Sum64(); k != 0 {
		return k
	}
	return 1 // 0 marks an empty slot in the trainer's table
}

// Allowed reports which abstract actions are open: fold only when a bet is
// faced, a raise only below the cap and when the table allows one, and no
// limp (a call of the big blind before anyone has raised): the strategy
// never limps. Other players' limps are on the tree all the same; the
// trainer deals them as chance events (see LimpSpot).
func (in *Info) Allowed(s *sdk.State) [NumActions]bool {
	return [NumActions]bool{
		F: s.Legal.Fold && s.Legal.Call > 0,
		C: !in.LimpSpot(s),
		R: in.Raises < in.Cap && s.Legal.CanRaise(),
	}
}

// LimpSpot reports whether the seat could limp here: before the flop,
// nobody has raised, and it owes chips (the small blind's completion
// included).
func (in *Info) LimpSpot(s *sdk.State) bool {
	return in.Round == sdk.Preflop && in.Raises == 0 && s.Legal.Call > 0
}

// Abstract is the Info of the seat to act in s. hs, when not nil, is the
// postflop hand-strength source (the trainer's per-board cache); nil
// computes it from the cards.
func Abstract(s *sdk.State, hs HSFunc) Info {
	n := len(s.Seats)
	in := Info{Round: s.Round}
	// Preflop: walk the preflop moves in order.
	raises, lastRaiser := 0, -1
	var seq []byte
	for _, e := range s.History {
		if e.Round != sdk.Preflop {
			break
		}
		switch e.Kind {
		case sdk.Fold:
			seq = append(seq, 'F')
		case sdk.Check:
			seq = append(seq, 'C')
		case sdk.Call:
			seq = append(seq, 'C') // before any raise, a limp: on the tree since cfr6-v2
			if raises == 0 {
				in.Limpers++
			}
		case sdk.Raise:
			lastRaiser = e.Seat
			if raises < PreflopCap {
				raises++
				seq = append(seq, 'R')
			} else { // past the cap: the sequence saturates
				seq = append(seq, 'C')
				in.OffTree = true
			}
		}
	}
	if s.Round == sdk.Preflop {
		in.Seq, in.Raises, in.Cap = seq, raises, PreflopCap
		in.Hand169 = Hand169(s.Hole)
		in.Deep = effectiveStack(s) > deepStackBBs*s.BigBlind
		return in
	}
	// Postflop: this round's moves, and who could bet when it began.
	start := len(s.History)
	for i, e := range s.History {
		if e.Round == s.Round {
			start = i
			break
		}
	}
	in.K = canBetAtStart(s, start)
	in.Cap = MultiwayCap
	if in.K == 2 {
		in.Cap = HeadsUpCap
	}
	r := 0
	for _, e := range s.History[start:] {
		switch e.Kind {
		case sdk.Fold:
			in.Seq = append(in.Seq, 'F')
		case sdk.Check, sdk.Call:
			in.Seq = append(in.Seq, 'C')
		case sdk.Raise:
			if r < in.Cap {
				r++
				in.Seq = append(in.Seq, 'R')
			} else {
				in.Seq = append(in.Seq, 'C')
				in.OffTree = true
			}
		}
	}
	in.Raises = r
	in.Aggr = aggressor(s, lastRaiser, n)
	in.SPR = sprClass(effectiveStack(s), s.Pot)
	in.Bucket = Bucket(s.Hole, s.Board, hs)
	return in
}

// effectiveStack is the most the seat to act can lose this hand from now:
// its stack, capped by the deepest other live stack.
func effectiveStack(s *sdk.State) int {
	other := 0
	for i, x := range s.Seats {
		if i != s.Seat && !x.Folded {
			other = max(other, x.Stack)
		}
	}
	return min(s.Stack, other)
}

func sprClass(eff, pot int) int {
	switch {
	case pot <= 0 || eff < pot:
		return 0
	case eff < 3*pot:
		return 1
	case eff < 8*pot:
		return 2
	}
	return 3
}

// canBetAtStart counts the seats that could still bet when the round
// began: live, with chips behind before this round's moves.
func canBetAtStart(s *sdk.State, start int) int {
	put := make([]int, len(s.Seats))
	for _, e := range s.History[start:] {
		put[e.Seat] += e.Cost
	}
	k := 0
	for i, x := range s.Seats {
		folded := x.Folded
		if folded { // folded this round: it was live at the start
			for _, e := range s.History[start:] {
				if e.Seat == i && e.Kind == sdk.Fold {
					folded = false
				}
			}
		}
		if !folded && x.Stack+put[i] > 0 {
			k++
		}
	}
	return k
}

// aggressor places the last preflop raiser relative to the hero in the
// postflop order (first seat after the button acts first).
func aggressor(s *sdk.State, raiser, n int) int {
	switch {
	case raiser < 0:
		return 3
	case raiser == s.Seat:
		return 0
	}
	pos := func(seat int) int { return (seat - s.Button - 1 + 2*n) % n }
	if pos(raiser) < pos(s.Seat) {
		return 1
	}
	return 2
}

// Hand169 is the starting-hand class: pairs 0-12 (22..AA), then suited and
// offsuit hands on a 13x13 grid's off-diagonal halves.
func Hand169(h [2]sdk.Card) int {
	a, b := h[0].Rank(), h[1].Rank()
	if a < b {
		a, b = b, a
	}
	if a == b {
		return a
	}
	idx := a*(a-1)/2 + b // 0..77 over a > b
	if h[0].Suit() == h[1].Suit() {
		return 13 + idx
	}
	return 13 + 78 + idx
}

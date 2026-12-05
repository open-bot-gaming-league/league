// Package nn is a six-max no-limit hold'em player that is a neural net:
// the state encoding the net was trained on, its 13-entry action menu, the
// forward pass of the net (a pre-LayerNorm residual MLP) and the draw of a
// move from its output.
package nn

import (
	"fmt"
	"math"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The state is a set of binary features (the indices of the ones) and a
// fixed block of reals. Seats are relative to the player: 0 is itself, 1
// the next chair clockwise, and so on.
// MaxSeats is the most chairs a table may have: the encoding has a slot
// for each seat relative to the player's own.
const MaxSeats = nSeats

func mustFit(s sdk.State) {
	if len(s.Seats) > MaxSeats {
		panic(fmt.Sprintf("nn: a table of %d chairs; this player plays at most %d", len(s.Seats), MaxSeats))
	}
}

const (
	nSeats  = 6
	histLen = 24 // the most recent moves kept

	// Binary blocks: offsets into the NB multi-hot vector.
	bCards  = 0            // hole, flop, turn, river: 52 each
	bStreet = bCards + 208 // 4
	bSeats  = bStreet + 4  // per seat: dealt, folded, all-in, last aggressor, position (6)
	seatB   = 10
	bMask   = bSeats + 60 // the menu's legal entries
	bHist   = bMask + 13  // per move: seat (6), round (4), kind (5)
	histB   = 15
	bMade   = bHist + 360 // made-hand category (9), pocket pair (1)
	bClass  = bMade + 10  // the 169 starting-hand classes
	NB      = bClass + 169
	MaxOnes = 128

	// Reals: offsets into the R block.
	rSeats  = 0           // per seat: stack, bet, committed (in 100 bb)
	rPot    = rSeats + 18 // 8
	rHist   = rPot + 8    // per move: chips in / pot before, stack after
	rStats  = rHist + 48  // per opponent: 8 statistics (left at 0: this player is not shown any)
	statLen = 8
	rPrint  = rStats + 5*statLen // per opponent: a 6-number style fingerprint (left at 0)
	R       = rPrint + 5*6
)

// Obs is one encoded state.
type Obs struct {
	Ones  [MaxOnes]uint16
	N     int
	Reals [R]float32
}

func (o *Obs) set(i int) {
	if o.N < MaxOnes {
		o.Ones[o.N] = uint16(i)
		o.N++
	}
}

var posIndex = map[string]int{"BTN": 0, "SB": 1, "BB": 2, "UTG": 3, "UTG1": 3, "LJ": 3, "HJ": 4, "CO": 5}

// Move kinds as the encoding names them.
const (
	kFold = iota
	kCheck
	kCall
	kRaise
	kAllIn
)

// move is one entry of the hand's history with what the encoding reads.
type move struct {
	seat  int
	round sdk.Round
	kind  int
	delta int // chips it put in
	stack int // the seat's chips behind afterwards
	pot   int // the pot afterwards
}

// table is a State read the way the encoding needs it.
type table struct {
	s         sdk.State
	n         int
	dealt     []bool
	dealtList []int // dealt chairs in chair order
	committed []int // chips each chair has put in this hand, blinds included
	moves     []move
	position  map[int]string
	curBet    int // the bet to match this round
	minInc    int // the smallest full raise increment this round
}

func nextIn(seats []int, from int) int {
	for _, s := range seats {
		if s > from {
			return s
		}
	}
	return seats[0]
}

// blindChairs is the small and big blind of a hand with these dealt chairs
// (heads-up the button is the small blind).
func blindChairs(button int, dealt []int) (sb, bb int) {
	if len(dealt) == 2 {
		sb = button
		if !contains(dealt, button) {
			sb = nextIn(dealt, button)
		}
	} else {
		sb = nextIn(dealt, button)
	}
	return sb, nextIn(dealt, sb)
}

func contains(xs []int, x int) bool {
	for _, y := range xs {
		if y == x {
			return true
		}
	}
	return false
}

// positions names the dealt chairs: BTN, SB, BB, then from the first to
// act before the flop: UTG, UTG1, LJ, HJ, CO as many as there are.
func positions(button int, dealt []int) map[int]string {
	out := map[int]string{}
	n := len(dealt)
	if n < 2 {
		return out
	}
	sb, bb := blindChairs(button, dealt)
	btn := button
	if !contains(dealt, btn) {
		btn = -1
	} else {
		out[btn] = "BTN"
	}
	if n == 2 {
		out[bb] = "BB"
		return out
	}
	out[sb], out[bb] = "SB", "BB"
	var rest []int
	for s := nextIn(dealt, bb); s != sb && s != btn; s = nextIn(dealt, s) {
		rest = append(rest, s)
	}
	names := [][]string{{}, {"CO"}, {"HJ", "CO"}, {"UTG", "HJ", "CO"}, {"UTG", "LJ", "HJ", "CO"},
		{"UTG", "UTG1", "LJ", "HJ", "CO"}}
	if len(rest) < len(names) {
		for k, s := range rest {
			out[s] = names[len(rest)][k]
		}
	}
	return out
}

func read(s sdk.State) *table {
	t := &table{s: s, n: len(s.Seats)}
	acted := make([]bool, t.n)
	costs := make([]int, t.n)
	for _, e := range s.History {
		acted[e.Seat] = true
		costs[e.Seat] += e.Cost
	}
	t.dealt = make([]bool, t.n)
	for j, o := range s.Seats {
		t.dealt[j] = !o.Folded || acted[j]
		if t.dealt[j] {
			t.dealtList = append(t.dealtList, j)
		}
	}
	t.position = positions(s.Button, t.dealtList)
	// Blinds are not moves: what the pot holds beyond every move's chips is
	// the blinds. Each blind seat paid its blind, or what it had.
	t.committed = make([]int, t.n)
	copy(t.committed, costs)
	blinds := s.Pot
	for _, c := range costs {
		blinds -= c
	}
	sbAmount, bbAmount := s.BigBlind/2, s.BigBlind
	paid := make([]int, t.n)
	if len(t.dealtList) >= 2 {
		sb, bb := blindChairs(s.Button, t.dealtList)
		// A chair whose stack and moves add up to less than its blind went
		// all in posting it; the pot's remainder says how much.
		known := blinds
		var unknown []int
		for _, c := range [][2]int{{sb, sbAmount}, {bb, bbAmount}} {
			chair, amount := c[0], c[1]
			switch {
			case s.Round == sdk.Preflop:
				// This round's chips are the blind and its preflop moves.
				pre := 0
				for _, e := range s.History {
					if e.Seat == chair && e.Round == sdk.Preflop {
						pre += e.Cost
					}
				}
				paid[chair] = s.Seats[chair].InRound - pre
			case s.Seats[chair].Stack+costs[chair] > 0:
				paid[chair] = amount // it had chips left after the blind, so it paid it all
			default:
				unknown = append(unknown, chair) // all in posting it, or exactly the blind
				continue
			}
			known -= paid[chair]
		}
		// Each unknown chair went all in posting its blind, or posted it
		// exactly. One unknown chair paid what is left. Two left a sum the
		// State cannot split (20/60 and 30/50 look alike after the
		// preflop), so they share it in proportion to their blinds, kept
		// where a split is possible: each paid at least a chip and at most
		// its blind. An estimate, exact when both paid in full.
		switch len(unknown) {
		case 1:
			paid[unknown[0]] = known
		case 2:
			lo, hi := max(1, known-bbAmount), min(sbAmount, known-1)
			sb := min(max(known*sbAmount/(sbAmount+bbAmount), lo), hi)
			paid[unknown[0]], paid[unknown[1]] = sb, known-sb
		}
		for j := range paid {
			t.committed[j] += paid[j]
		}
	}
	// The history with stacks and pot after each move.
	stack := make([]int, t.n)
	for j, o := range s.Seats {
		stack[j] = o.Stack + costs[j] // chips behind before its first move
	}
	pot := blinds
	for _, e := range s.History {
		stack[e.Seat] -= e.Cost
		pot += e.Cost
		k := map[sdk.Kind]int{sdk.Fold: kFold, sdk.Check: kCheck, sdk.Call: kCall, sdk.Raise: kRaise}[e.Kind]
		if e.Kind == sdk.Raise && stack[e.Seat] == 0 {
			k = kAllIn
		}
		t.moves = append(t.moves, move{seat: e.Seat, round: e.Round, kind: k, delta: e.Cost, stack: stack[e.Seat], pot: pot})
	}
	// This round's bet to match and smallest full raise.
	t.minInc = s.BigBlind
	if s.Round == sdk.Preflop {
		bbBet := 0
		if len(t.dealtList) >= 2 {
			_, bb := blindChairs(s.Button, t.dealtList)
			bbBet = paid[bb]
		}
		t.curBet = max(s.BigBlind, bbBet)
	}
	for _, e := range s.History {
		if e.Round != s.Round || e.Kind != sdk.Raise {
			continue
		}
		if inc := e.To - t.curBet; inc >= t.minInc {
			t.minInc = inc
		}
		t.curBet = max(t.curBet, e.To)
	}
	return t
}

// fullRaise reports a full raise open to the player (not only a short all-in).
func (t *table) fullRaise() bool {
	return t.s.Legal.CanRaise() && t.s.Legal.MaxTo >= t.curBet+t.minInc
}

func (t *table) live() int {
	n := 0
	for _, j := range t.dealtList {
		if !t.s.Seats[j].Folded {
			n++
		}
	}
	return n
}

// capStacks removes from every other seat the chips beyond the player's
// own starting chips: chips it can neither win nor lose. The net was
// trained with every seat on the same stack.
func (t *table) capStacks() {
	me := t.s.Seat
	heroTotal := t.s.Seats[me].Stack + t.committed[me]
	seats := append([]sdk.SeatState(nil), t.s.Seats...)
	excess := make([]int, t.n)
	for j := range seats {
		if j == me {
			continue
		}
		if e := seats[j].Stack + t.committed[j] - heroTotal; e > 0 {
			excess[j] = e
			seats[j].Stack = max(0, seats[j].Stack-e)
		}
	}
	t.s.Seats = seats
	for k := range t.moves {
		if e := excess[t.moves[k].seat]; e > 0 {
			t.moves[k].stack = max(0, t.moves[k].stack-e)
		}
	}
}

// effective is the player's stack against the largest live opponent's,
// each with this round's chips.
func (t *table) effective() int {
	me := t.s.Seats[t.s.Seat]
	opp := 0
	for _, j := range t.dealtList {
		if j != t.s.Seat && !t.s.Seats[j].Folded {
			opp = max(opp, t.s.Seats[j].Stack+t.s.Seats[j].InRound)
		}
	}
	return min(me.Stack+me.InRound, opp)
}

// Encode writes the State's encoding into o and returns the menu's legal
// mask.
//
// It plays tables of at most MaxSeats chairs (the encoding has six seat
// slots) and panics on a larger one.
func Encode(s sdk.State, o *Obs) Mask {
	mustFit(s)
	t := read(s)
	t.capStacks()
	return t.encode(o)
}

func (t *table) encode(o *Obs) Mask {
	s := t.s
	o.N = 0
	clear(o.Reals[:])
	bb := float32(s.BigBlind)
	for _, c := range s.Hole {
		o.set(bCards + int(c))
	}
	for i, c := range s.Board {
		blk := 1
		if i == 3 {
			blk = 2
		} else if i == 4 {
			blk = 3
		}
		o.set(bCards + 52*blk + int(c))
	}
	o.set(bStreet + int(s.Round))

	lastAgg := -1
	for _, m := range t.moves {
		if m.kind == kRaise || m.kind == kAllIn {
			lastAgg = m.seat
		}
	}
	for r := 0; r < nSeats && r < t.n; r++ {
		j := (s.Seat + r) % t.n
		seat := s.Seats[j]
		b := bSeats + r*seatB
		if t.dealt[j] {
			o.set(b)
		}
		if seat.Folded && t.dealt[j] {
			o.set(b + 1)
		}
		if t.dealt[j] && !seat.Folded && seat.Stack == 0 {
			o.set(b + 2)
		}
		if j == lastAgg {
			o.set(b + 3)
		}
		if p, ok := t.position[j]; ok {
			o.set(b + 4 + posIndex[p])
		}
		o.Reals[rSeats+3*r] = float32(seat.Stack) / bb / 100
		o.Reals[rSeats+3*r+1] = float32(seat.InRound) / bb / 100
		o.Reals[rSeats+3*r+2] = float32(t.committed[j]) / bb / 100
	}

	pot := float32(s.Pot)
	toCall := float32(s.Legal.Call)
	eff := float32(t.effective())
	raiseMin := 0
	if t.fullRaise() {
		raiseMin = s.Legal.MinTo
	}
	p := o.Reals[rPot:]
	p[0] = pot / bb / 100
	p[1] = toCall / bb / 100
	p[2] = toCall / max(pot+toCall, 1)
	p[3] = float32(math.Log1p(float64(eff / max(pot, 1))))
	p[4] = float32(raiseMin) / max(pot, 1)
	p[5] = float32(t.live()) / nSeats
	p[6] = eff / bb / 100
	p[7] = float32(len(t.moves)) / 32

	mask := t.mask()
	for i := range NActions {
		if mask.Has(i) {
			o.set(bMask + i)
		}
	}

	k := 0
	for i := len(t.moves) - 1; i >= 0 && k < histLen; i-- {
		m := t.moves[i]
		b := bHist + k*histB
		o.set(b + ((m.seat-s.Seat)%t.n+t.n)%t.n)
		o.set(b + 6 + int(m.round))
		o.set(b + 10 + m.kind)
		before := float32(m.pot - m.delta)
		o.Reals[rHist+2*k] = float32(m.delta) / max(before, 1)
		o.Reals[rHist+2*k+1] = float32(m.stack) / bb / 100
		k++
	}

	h := s.Hole
	if len(s.Board) >= 3 {
		o.set(bMade + engine.HandCategory(sdk.Strength(h[:], s.Board)))
	} else if h[0].Rank() == h[1].Rank() {
		o.set(bMade + 9)
	}
	o.set(bClass + classIndex(h[0], h[1]))
	return mask
}

// classIndex is the starting-hand class: 13 pairs, 78 suited, 78 offsuit.
func classIndex(a, b sdk.Card) int {
	hi, lo := a.Rank(), b.Rank()
	if hi < lo {
		hi, lo = lo, hi
	}
	if hi == lo {
		return hi
	}
	t := hi*(hi-1)/2 + lo
	if a.Suit() == b.Suit() {
		return 13 + t
	}
	return 13 + 78 + t
}

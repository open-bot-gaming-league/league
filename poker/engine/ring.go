package engine

import (
	"fmt"
	"slices"
)

// A ring hand: no-limit hold'em for 2 to 9 seats, with each seat's own
// stack, side pots and a moving button: the hand of a table whose stacks
// carry from one hand to the next. Chips are integers, and wagers are "to"
// amounts: the chips a seat will have in this betting round, blinds
// included.
//
// The rules:
//   - Blinds. The small blind is the first seat after the button, the big
//     blind the next; heads-up the button posts the small blind. A seat
//     short of its blind posts all it has and is all-in. The amount to call
//     preflop is the full big blind even when the big blind is short.
//   - Order. Preflop the first seat after the big blind acts first;
//     after the flop the first seat after the button that can still act.
//     Heads-up that makes the button first preflop and last after.
//   - Raises. A raise must add at least the last full bet or raise of the
//     round (the big blind to open). Where wagering is open to a seat (it
//     has more than the call, another seat can still bet, and the betting
//     is open to it: below), all-in is always one of its wagers; short of
//     a full raise it is the only one (MinTo == MaxTo). A short all-in does
//     not reopen the betting: a seat that has already acted in the round
//     may then only call or fold, unless the wagers since it last acted add
//     up to a full raise; a seat yet to act may still raise. An all-in
//     opening bet below the big blind is raised by at least a big blind:
//     over a 30 all-in at 50/100 the smallest raise is to 130. These are
//     the league's choices, taken from Robert's Rules of Poker as published
//     at homepokertourney.org/mobile/roberts-rules-of-poker.htm, no-limit
//     section, rules 2 to 4; other editions word them differently.
//   - Folds. A seat may fold only when it faces a bet.
//   - Pots. Each all-in level makes a pot of what every seat put in up to
//     that level; a pot goes to the best live hand among the seats that
//     reached its level. A level only one seat reached (an uncalled bet) goes
//     back to it. Ties split a pot evenly; the odd chips go one each to the
//     tied winners in seat order from the first seat after the button.
//   - Runout. When at most one seat can still bet, the rest of the board is
//     dealt at once.

// ActionKind is a move's kind.
type ActionKind uint8

const (
	ActFold ActionKind = iota
	ActCheck
	ActCall
	ActBet // a bet or raise, to a "to" amount
)

// TableLegal is everything the seat to act may do. A bet or raise may
// take the seat to any whole number of chips in this round from MinTo to
// MaxTo; MaxTo is all-in. When the seat is short of a full minimum raise,
// all-in is its only wager: MinTo == MaxTo.
type TableLegal struct {
	Fold  bool
	Check bool
	Call  int  // chips a call adds; 0 when there is nothing to call (Check)
	Wager bool // a bet or raise is possible: MinTo and MaxTo are set
	// Raise says what a wager is called: a raise when a seat has chips in
	// this round (the blinds count), else a bet.
	Raise        bool
	MinTo, MaxTo int
}

// RingSeat is one chair in a ring hand.
type RingSeat struct {
	Stack   int // chips behind
	InRound int // chips put in this betting round, blinds included
	Put     int // chips put in this hand
	Hole    [2]Card
	Folded  bool
	AllIn   bool
	toAct   bool // owes an action in this round
	faced   int  // the bet it last acted at; -1 if it has not acted since the betting last opened
}

func (s *RingSeat) live() bool   { return !s.Folded }
func (s *RingSeat) canBet() bool { return !s.Folded && !s.AllIn }

// RingAction is one action taken in a ring hand. Blinds are not actions.
type RingAction struct {
	Seat, Round int
	Kind        ActionKind
	To          int // ActBet: the seat's chips in the round after it; ActCall: the same
	Cost        int // chips the seat added
	AllIn       bool
}

// RingHand is one hand at a ring table.
type RingHand struct {
	Seats  []RingSeat
	Button int
	SB, BB int
	Log    []RingAction

	board    [5]Card
	round    int // 0 preflop .. 3 river
	actor    int // -1 once over
	bet      int // the most any seat has in this round: what a call matches
	minRaise int // the size a full raise must add
	over     bool
	showdown bool
	won      []int
}

// RingCards is the cards a ring hand of n seats needs: two hole cards
// each, then the five board cards in the order they come.
func RingCards(n int) int { return 2*n + 5 }

// NewRingHand deals a hand. stacks are the seats' chips (each > 0; 2 to 9
// seats), button the button's seat, sb and bb the blinds, and cards
// RingCards(len(stacks)) different cards: seat 0's hole cards, seat 1's,
// ..., then the board.
func NewRingHand(stacks []int, button, sb, bb int, cards []Card) (*RingHand, error) {
	n := len(stacks)
	switch {
	case n < 2 || n > 9:
		return nil, fmt.Errorf("engine: a ring hand has 2 to 9 seats, not %d", n)
	case button < 0 || button >= n:
		return nil, fmt.Errorf("engine: button %d is not a seat of %d", button, n)
	case sb <= 0 || bb < sb:
		return nil, fmt.Errorf("engine: blinds %d/%d", sb, bb)
	case len(cards) != RingCards(n):
		return nil, fmt.Errorf("engine: %d seats need %d cards, not %d", n, RingCards(n), len(cards))
	}
	var used uint64
	for _, c := range cards {
		if c >= maxDeck || used&(1<<c) != 0 {
			return nil, fmt.Errorf("engine: cards %v are not %d different cards", cards, len(cards))
		}
		used |= 1 << c
	}
	h := &RingHand{Seats: make([]RingSeat, n), Button: button, SB: sb, BB: bb, actor: -1}
	for i, s := range stacks {
		if s <= 0 {
			return nil, fmt.Errorf("engine: seat %d has %d chips; a seat in the hand needs some", i, s)
		}
		h.Seats[i] = RingSeat{Stack: s, Hole: [2]Card{cards[2*i], cards[2*i+1]}, toAct: true, faced: -1}
	}
	copy(h.board[:], cards[2*n:])
	sbSeat := (button + 1) % n
	if n == 2 {
		sbSeat = button
	}
	bbSeat := (sbSeat + 1) % n
	h.post(sbSeat, sb)
	h.post(bbSeat, bb)
	h.bet, h.minRaise = bb, bb
	h.next(bbSeat)
	return h, nil
}

func (h *RingHand) post(i, blind int) {
	s := &h.Seats[i]
	pay := min(blind, s.Stack)
	s.Stack -= pay
	s.InRound += pay
	s.Put += pay
	s.AllIn = s.Stack == 0
}

// Over reports whether the hand has ended.
func (h *RingHand) Over() bool { return h.over }

// Showdown reports whether it ended at a showdown (more than one live hand).
func (h *RingHand) Showdown() bool { return h.showdown }

// ToAct is the seat to act, or -1 once the hand is over.
func (h *RingHand) ToAct() int { return h.actor }

// Round is the betting round: 0 preflop, 1 flop, 2 turn, 3 river.
func (h *RingHand) Round() int { return h.round }

// Board is the board dealt so far.
func (h *RingHand) Board() []Card {
	return h.board[:[...]int{0, 3, 4, 5}[h.round]]
}

// Pot is every chip put in this hand.
func (h *RingHand) Pot() int {
	p := 0
	for i := range h.Seats {
		p += h.Seats[i].Put
	}
	return p
}

// Clone is an independent copy of h: playing on one leaves the other as
// it was. A solver's traversal branches with it.
func (h *RingHand) Clone() *RingHand {
	c := *h
	c.Seats = slices.Clone(h.Seats)
	c.Log = slices.Clone(h.Log)
	c.won = slices.Clone(h.won)
	return &c
}

// Won is what each seat took from the pots, uncalled chips returned
// included; nil until the hand is over. A seat's result for the hand is
// Won[i] - Seats[i].Put.
func (h *RingHand) Won() []int { return h.won }

// HandName is what a seat's hole cards make with the whole board, as a
// showdown names it: "two pair", "a flush". It reads all five board cards,
// so call it only once the hand is over.
func (h *RingHand) HandName(seat int) string {
	s := &h.Seats[seat]
	return CategoryName(HandCategory(holdemStrength(append(s.Hole[:], h.board[:]...))))
}

// Legal is what the seat to act may do.
func (h *RingHand) Legal() TableLegal {
	if h.over {
		return TableLegal{}
	}
	s := &h.Seats[h.actor]
	var l TableLegal
	if owe := h.bet - s.InRound; owe > 0 {
		l.Fold, l.Call = true, min(owe, s.Stack)
	} else {
		l.Check = true
	}
	allIn := s.InRound + s.Stack
	reopened := s.faced < 0 || h.bet-s.faced >= h.minRaise
	if !reopened || allIn <= h.bet || h.othersCanBet(h.actor) == 0 {
		return l
	}
	l.Wager, l.Raise, l.MaxTo = true, h.bet > 0, allIn
	l.MinTo = min(h.bet+h.minRaise, allIn)
	return l
}

func (h *RingHand) othersCanBet(i int) int {
	n := 0
	for j := range h.Seats {
		if j != i && h.Seats[j].canBet() {
			n++
		}
	}
	return n
}

// Play plays the seat to act's move: kind, and for ActBet the "to" amount.
func (h *RingHand) Play(kind ActionKind, to int) error {
	if h.over {
		return fmt.Errorf("engine: the hand is over")
	}
	l, i := h.Legal(), h.actor
	s := &h.Seats[i]
	a := RingAction{Seat: i, Round: h.round, Kind: kind}
	switch kind {
	case ActFold:
		if !l.Fold {
			return fmt.Errorf("engine: no fold here: nothing to call")
		}
		s.Folded = true
	case ActCheck:
		if !l.Check {
			return fmt.Errorf("engine: no check here: %d to call", h.bet-s.InRound)
		}
	case ActCall:
		if l.Call == 0 {
			return fmt.Errorf("engine: no call here: nothing to call")
		}
		a.Cost = l.Call
		h.pay(s, l.Call)
		a.To = s.InRound
	case ActBet:
		if !l.Wager {
			return fmt.Errorf("engine: no bet or raise here")
		}
		if to < l.MinTo || to > l.MaxTo {
			return fmt.Errorf("engine: a wager here goes to %d-%d chips (all-in %d), not %d", l.MinTo, l.MaxTo, l.MaxTo, to)
		}
		a.Cost, a.To = to-s.InRound, to
		h.pay(s, to-s.InRound)
		if add := to - h.bet; add >= h.minRaise {
			h.minRaise = add // a full raise: everyone who can still bet owes an answer and may raise again
			for j := range h.Seats {
				if o := &h.Seats[j]; j != i && o.canBet() {
					o.toAct, o.faced = true, -1
				}
			}
		} else {
			for j := range h.Seats { // a short all-in: those who acted owe an answer; Legal says whether they may raise
				if o := &h.Seats[j]; j != i && o.canBet() {
					o.toAct = true
				}
			}
		}
		h.bet = to
	default:
		return fmt.Errorf("engine: no action kind %d", kind)
	}
	a.AllIn = s.AllIn
	s.toAct, s.faced = false, h.bet
	h.Log = append(h.Log, a)
	h.next(i)
	return nil
}

func (h *RingHand) pay(s *RingSeat, chips int) {
	s.Stack -= chips
	s.InRound += chips
	s.Put += chips
	s.AllIn = s.Stack == 0
}

// next moves the hand on from seat from: to the next seat that owes an
// action, else to the next round (or straight to the river when at most one
// seat can still bet), else to the settlement.
func (h *RingHand) next(from int) {
	n, live := len(h.Seats), 0
	for j := range h.Seats {
		if h.Seats[j].live() {
			live++
		}
	}
	if live == 1 {
		h.settle()
		return
	}
	for k := 1; k <= n; k++ {
		if j := (from + k) % n; h.Seats[j].canBet() && h.Seats[j].toAct && (h.bet > h.Seats[j].InRound || h.othersCanBet(j) > 0) {
			h.actor = j
			return
		}
	}
	for {
		if h.round == 3 {
			h.showdown = true
			h.settle()
			return
		}
		h.round++
		h.bet, h.minRaise = 0, h.BB
		betting := 0
		for j := range h.Seats {
			s := &h.Seats[j]
			s.InRound = 0
			s.toAct, s.faced = s.canBet(), -1
			if s.canBet() {
				betting++
			}
		}
		if betting >= 2 {
			for k := 1; k <= n; k++ {
				if j := (h.Button + k) % n; h.Seats[j].canBet() {
					h.actor = j
					return
				}
			}
		}
	}
}

// settle pays every pot (see the rules at the top of this file).
func (h *RingHand) settle() {
	h.over, h.actor = true, -1
	n := len(h.Seats)
	h.won = make([]int, n)
	strength := make([]uint32, n)
	if h.showdown {
		for j := range h.Seats {
			if s := &h.Seats[j]; s.live() {
				strength[j] = holdemStrength(append(s.Hole[:], h.board[:]...))
			}
		}
	}
	var levels []int
	for j := range h.Seats {
		if p := h.Seats[j].Put; p > 0 && !slices.Contains(levels, p) {
			levels = append(levels, p)
		}
	}
	slices.Sort(levels)
	below := 0
	for _, lv := range levels {
		pot := 0
		var reached []int // live seats that put in at least lv
		for j := range h.Seats {
			s := &h.Seats[j]
			pot += min(s.Put, lv) - min(s.Put, below)
			if s.live() && s.Put >= lv {
				reached = append(reached, j)
			}
		}
		below = lv
		if len(reached) == 0 {
			// Unreachable: the top level is a live seat's or an uncalled
			// bet's, and a seat folds only to a bet bigger than its own.
			// Should it happen, the pot goes to the live hands.
			for j := range h.Seats {
				if h.Seats[j].live() {
					reached = append(reached, j)
				}
			}
		}
		best := uint32(0)
		for _, j := range reached {
			best = max(best, strength[j])
		}
		var winners []int
		for k := 1; k <= n; k++ {
			if j := (h.Button + k) % n; slices.Contains(reached, j) && strength[j] == best {
				winners = append(winners, j)
			}
		}
		share, odd := pot/len(winners), pot%len(winners)
		for k, j := range winners {
			h.won[j] += share
			if k < odd {
				h.won[j]++
			}
		}
	}
	for j := range h.Seats {
		h.Seats[j].Stack += h.won[j]
	}
}

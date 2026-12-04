// Package session runs OBGL's 6-max sessions: tables of bots with real
// stacks, each playing a deterministic deal order until a hand cap or a
// cutoff that is only ever applied between hands.
//
// Amounts are integers in hundredths of a big blind. The table's blinds are
// 50/100, so one unit is one chip and 100 units are a big blind.
package session

import (
	"fmt"
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// The table's blinds and buy-in, in hundredths of a big blind (chips).
const (
	SmallBlind = 50
	BigBlind   = 100
	BuyIn      = 200 * BigBlind
)

// View is what a seat sees when it is to act.
type View struct {
	Hand    int // which hand of the table this is, from 1
	Seat    int
	Button  int
	Round   int // 0 preflop, 1 flop, 2 turn, 3 river
	Hole    [2]engine.Card
	Board   []engine.Card
	Stacks  []int // every seat's chips behind
	InRound []int // every seat's chips in this betting round
	Put     []int // every seat's chips in this hand
	Folded  []bool
	Legal   engine.TableLegal
	History []engine.RingAction // this hand's actions so far
	// Rand is this seat's random source for the whole table: draw from it,
	// and the same seed replays the same table.
	Rand *rand.Rand
}

// Move is a seat's decision: a kind, and for engine.ActBet the "to" amount.
type Move struct {
	Kind engine.ActionKind
	To   int
}

// Player plays a seat.
type Player interface {
	Act(v View) Move
}

// Config is one table.
type Config struct {
	Seed    uint64
	Players []Player // 2 to 9; a seat's index is its chair
	// HandCap is the most hands the table plays.
	HandCap int
	// Stop, if set, is asked before every hand after the first whether to
	// stop now: the only place a table can be cut off, so a hand once
	// started is always finished. played is the hands played so far.
	Stop func(played int) bool
	// OnHand, if set, is called after every hand.
	OnHand func(HandRecord)
}

// HandRecord is a finished hand.
type HandRecord struct {
	Hand   int
	Button int
	Ring   *engine.RingHand // the hand itself: its log, board and holes
	Net    []int            // each seat's result in the hand
	Stacks []int            // each seat's chips after it, before any rebuy
}

// Result is how a table went.
type Result struct {
	Hands   int
	Stopped string // "cap" or "stop"
	Stacks  []int  // chips at the end
	Bought  []int  // chips bought in: the first buy-in and every rebuy
	Rebuys  []int
	Net     []int // Stacks - Bought
}

// Deck is the cards of hand k at a table with this seed: drawn from its
// own stream, so no hand's cards depend on how many hands came before.
func Deck(seed uint64, hand, seats int) []engine.Card {
	p := rand.New(rand.NewPCG(seed, uint64(hand))).Perm(52)
	cs := make([]engine.Card, engine.RingCards(seats))
	for i := range cs {
		cs[i] = engine.Card(p[i])
	}
	return cs
}

// The streams a table's seed feeds: stream 0 places the button, stream k
// (from 1) deals hand k, and stream seatStream+i is seat i's Rand.
const seatStream = 1 << 32

// Play plays a table.
func Play(cfg Config) (Result, error) {
	n := len(cfg.Players)
	if n < 2 || n > 9 {
		return Result{}, fmt.Errorf("session: a table has 2 to 9 seats, not %d", n)
	}
	if cfg.HandCap < 1 {
		return Result{}, fmt.Errorf("session: hand cap %d", cfg.HandCap)
	}
	res := Result{Stacks: make([]int, n), Bought: make([]int, n), Rebuys: make([]int, n), Net: make([]int, n)}
	rands := make([]*rand.Rand, n)
	for i := range rands {
		rands[i] = rand.New(rand.NewPCG(cfg.Seed, seatStream+uint64(i)))
		res.Stacks[i], res.Bought[i] = BuyIn, BuyIn
	}
	button := rand.New(rand.NewPCG(cfg.Seed, 0)).IntN(n)
	res.Stopped = "cap"
	for k := 1; k <= cfg.HandCap; k++ {
		if k > 1 && cfg.Stop != nil && cfg.Stop(k-1) {
			res.Stopped = "stop"
			break
		}
		for i, s := range res.Stacks { // rebuy in place, between hands
			if s == 0 {
				res.Stacks[i] = BuyIn
				res.Bought[i] += BuyIn
				res.Rebuys[i]++
			}
		}
		h, err := engine.NewRingHand(res.Stacks, button, SmallBlind, BigBlind, Deck(cfg.Seed, k, n))
		if err != nil {
			return res, err
		}
		before := append([]int(nil), res.Stacks...)
		for !h.Over() {
			seat := h.ToAct()
			m := cfg.Players[seat].Act(view(h, k, seat, rands[seat]))
			if err := h.Play(m.Kind, m.To); err != nil {
				return res, fmt.Errorf("session: hand %d, seat %d (%T): %w", k, seat, cfg.Players[seat], err)
			}
		}
		rec := HandRecord{Hand: k, Button: button, Ring: h, Net: make([]int, n), Stacks: make([]int, n)}
		for i := range h.Seats {
			res.Stacks[i] = h.Seats[i].Stack
			rec.Stacks[i], rec.Net[i] = h.Seats[i].Stack, h.Seats[i].Stack-before[i]
		}
		res.Hands = k
		if cfg.OnHand != nil {
			cfg.OnHand(rec)
		}
		button = (button + 1) % n
	}
	for i := range res.Net {
		res.Net[i] = res.Stacks[i] - res.Bought[i]
	}
	return res, nil
}

func view(h *engine.RingHand, hand, seat int, r *rand.Rand) View {
	n := len(h.Seats)
	v := View{Hand: hand, Seat: seat, Button: h.Button, Round: h.Round(), Hole: h.Seats[seat].Hole,
		Board: append([]engine.Card(nil), h.Board()...), Stacks: make([]int, n), InRound: make([]int, n),
		Put: make([]int, n), Folded: make([]bool, n), Legal: h.Legal(),
		History: append([]engine.RingAction(nil), h.Log...), Rand: r}
	for i, s := range h.Seats {
		v.Stacks[i], v.InRound[i], v.Put[i], v.Folded[i] = s.Stack, s.InRound, s.Put, s.Folded
	}
	return v
}

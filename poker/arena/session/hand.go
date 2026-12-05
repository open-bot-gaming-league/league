package session

import (
	"sort"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// A hand's parts as the ring table's page shows them and a session's hand
// log stores them: facts about the hand, in chips, under the JSON names
// both use.

// Blind is a seat and an amount: what a blind posted, or a bet no one
// called that went back to its seat.
type Blind struct {
	Seat   int `json:"seat"`
	Amount int `json:"amount"`
}

// Event is an action. Kind is fold, check, call, bet (the first wager of a
// round after the flop) or raise; To is the seat's chips in the round after
// it, Cost the chips it added.
type Event struct {
	Seat  int    `json:"seat"`
	Round int    `json:"round"`
	Kind  string `json:"kind"`
	To    int    `json:"to"`
	Cost  int    `json:"cost"`
	AllIn bool   `json:"allIn"`
}

// Pot is a pot and the seats that can win it.
type Pot struct {
	Amount   int   `json:"amount"`
	Eligible []int `json:"eligible"`
}

// Blinds are what the small and big blind posted in h: no more than the
// seat had.
func Blinds(h *engine.RingHand) []Blind {
	sb := (h.Button + 1) % len(h.Seats)
	if len(h.Seats) == 2 {
		sb = h.Button
	}
	bb := (sb + 1) % len(h.Seats)
	return []Blind{{sb, min(h.SB, Start(h, sb))}, {bb, min(h.BB, Start(h, bb))}}
}

// Start is chair c's chips as h began.
func Start(h *engine.RingHand, c int) int {
	r, won := h.Seats[c], 0
	if w := h.Won(); w != nil {
		won = w[c]
	}
	return r.Stack - won + r.Put
}

// Events are a hand's actions.
func Events(h *engine.RingHand) []Event {
	es := []Event{}
	wagered := map[int]bool{0: true} // the big blind opens the betting before the flop
	for _, a := range h.Log {
		e := Event{Seat: a.Seat, Round: a.Round, To: a.To, Cost: a.Cost, AllIn: a.AllIn}
		switch a.Kind {
		case engine.ActFold:
			e.Kind = "fold"
		case engine.ActCheck:
			e.Kind = "check"
		case engine.ActCall:
			e.Kind = "call"
		default:
			e.Kind = "raise"
			if !wagered[a.Round] {
				e.Kind = "bet"
			}
			wagered[a.Round] = true
		}
		es = append(es, e)
	}
	return es
}

// Pots splits the chips put in into the main pot and side pots: one pot
// for each level an all-in seat still in the hand caps, each won only by
// the seats still in that put at least that much. A bet no one called is
// not in any pot: returned says whose it was and how much came back.
func Pots(h *engine.RingHand) (ps []Pot, returned *Blind) {
	top, second := -1, 0 // the seat that put the most, and the most any other put
	for i, s := range h.Seats {
		switch {
		case top < 0 || s.Put > h.Seats[top].Put:
			if top >= 0 {
				second = h.Seats[top].Put
			}
			top = i
		case s.Put > second:
			second = s.Put
		}
	}
	if extra := h.Seats[top].Put - second; extra > 0 {
		returned = &Blind{Seat: top, Amount: extra}
	}
	levels := map[int]bool{}
	for _, s := range h.Seats {
		if !s.Folded {
			levels[min(s.Put, second)] = levels[min(s.Put, second)] || s.AllIn
		}
	}
	var ls []int
	for l, allIn := range levels {
		if allIn || l == second {
			ls = append(ls, l)
		}
	}
	sort.Ints(ls)
	prev := 0
	for _, l := range ls {
		p := Pot{Eligible: []int{}}
		for i, s := range h.Seats {
			p.Amount += min(s.Put, l) - min(s.Put, prev)
			if !s.Folded && s.Put >= l {
				p.Eligible = append(p.Eligible, i)
			}
		}
		prev = l
		if p.Amount > 0 {
			ps = append(ps, p)
		}
	}
	return ps, returned
}

// Cards are cards by name: "As", "Td".
func Cards(cs []engine.Card) []string {
	out := make([]string, len(cs))
	for i, c := range cs {
		out[i] = c.String()
	}
	return out
}

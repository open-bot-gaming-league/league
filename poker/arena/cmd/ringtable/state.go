package main

import (
	"sort"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// state is a table as the page sees it: the hand being played, or the last
// one, for the page to play out, and each chair's running score. At a
// table only watched every hand is played whole; at a table with a person,
// a hand stops at each of their decisions, and they see only their own
// cards until a showdown.
type state struct {
	Table    string   `json:"table"`
	Seed     uint64   `json:"seed,string,omitempty"` // a decimal string; absent at a table with a person
	Hand     int      `json:"hand"`                  // the hand, from 1; 0 before the first
	Over     bool     `json:"over"`                  // no hand is in play: before the first, or this one is finished
	Done     bool     `json:"done"`
	Stopped  string   `json:"stopped,omitempty"` // once done: "cap", or "error"
	You      *int     `json:"you,omitempty"`     // the person's chair; absent at a table only watched
	Round    int      `json:"round"`             // 0 before the flop, then 1, 2, 3
	ToAct    int      `json:"toAct"`             // the chair to act; -1 when the hand is over
	Step     int      `json:"step"`              // the actions in the hand so far: act's step
	Legal    *legal   `json:"legal,omitempty"`   // the person's moves, on their turn only
	Button   int      `json:"button"`
	Blinds   []blind  `json:"blinds"`
	Board    []string `json:"board"` // what was dealt: 0, 3, 4 or 5 cards
	Showdown bool     `json:"showdown"`
	Seats    []seat   `json:"seats"`
	Events   []event  `json:"events"`
	Pots     []pot    `json:"pots"`               // the pots as the hand left them: main first, then side pots
	Returned *blind   `json:"returned,omitempty"` // a bet no one called, which went back to its seat
}

type blind struct {
	Seat   int `json:"seat"`
	Amount int `json:"amount"`
}

// seat is a chair: who sits there, how the last hand went for them, and
// their score since they sat down.
type seat struct {
	Chair   int      `json:"chair"`
	Name    string   `json:"name"`
	Start   int      `json:"start"` // chips as the hand began
	Stack   int      `json:"stack"` // chips after it, before any rebuy
	Put     int      `json:"put"`   // chips put in the hand
	Won     int      `json:"won"`   // chips taken from the pots
	Folded  bool     `json:"folded"`
	AllIn   bool     `json:"allIn"`
	InRound int      `json:"inRound"`         // chips put in this betting round
	Cards   []string `json:"cards"`           // hole cards; empty for a seat the person cannot see
	Holds   string   `json:"holds,omitempty"` // at a showdown, what a seat still in holds
	Hands   int      `json:"hands"`           // hands played in this chair since sitting down
	Net     int      `json:"net"`             // chips won since sitting down, rebuys counted as chips put in
	Rebuys  int      `json:"rebuys"`
	Fault   string   `json:"fault,omitempty"` // why it will stand up, if it stopped
}

// event is an action. kind is fold, check, call, bet (the first wager of a
// round after the flop) or raise; to is the seat's chips in the round
// after it, cost the chips it added.
type event struct {
	Seat  int    `json:"seat"`
	Round int    `json:"round"`
	Kind  string `json:"kind"`
	To    int    `json:"to"`
	Cost  int    `json:"cost"`
	AllIn bool   `json:"allIn"`
}

// pot is a pot and the seats that can win it.
type pot struct {
	Amount   int   `json:"amount"`
	Eligible []int `json:"eligible"`
}

func (tb *table) state() state {
	st := state{Table: tb.id, Seed: tb.seed, Done: tb.t.Done(), Over: true, ToAct: -1,
		Board: []string{}, Seats: []seat{}, Events: []event{}, Pots: []pot{}, Blinds: []blind{}}
	if tb.you >= 0 {
		st.Seed, st.You = 0, &tb.you
	}
	if st.Done {
		st.Stopped = tb.t.Result().Stopped
	}
	h, n := tb.t.Hand()
	st.Hand = n
	if h == nil {
		for c := range seats {
			st.Seats = append(st.Seats, tb.chair(c, nil))
		}
		return st
	}
	st.Button, st.Showdown, st.Over, st.Round, st.Step = h.Button, h.Showdown(), h.Over(), h.Round(), len(h.Log)
	if !st.Over { // a hand is only ever seen in play at the person's decision
		st.ToAct, st.Legal = h.ToAct(), legalOf(h.Legal())
	}
	st.Board = names(h.Board())
	for c := range h.Seats {
		st.Seats = append(st.Seats, tb.chair(c, h))
	}
	sb := (h.Button + 1) % len(h.Seats)
	if len(h.Seats) == 2 {
		sb = h.Button
	}
	bb := (sb + 1) % len(h.Seats)
	st.Blinds = []blind{{sb, min(h.SB, st.Seats[sb].Start)}, {bb, min(h.BB, st.Seats[bb].Start)}}
	st.Events = events(h)
	if st.Over {
		st.Pots, st.Returned = pots(h)
	}
	return st
}

// events are a hand's actions as the page shows them.
func events(h *engine.RingHand) []event {
	es := []event{}
	wagered := map[int]bool{0: true} // the big blind opens the betting before the flop
	for _, a := range h.Log {
		e := event{Seat: a.Seat, Round: a.Round, To: a.To, Cost: a.Cost, AllIn: a.AllIn}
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

// chair is the seat in chair c, with the hand h's part if there is one.
func (tb *table) chair(c int, h *engine.RingHand) seat {
	e := tb.t.Seated(c)
	s := seat{Chair: c, Name: e.Player.(*player).name, Stack: e.Stack, Start: e.Stack, Cards: []string{},
		Hands: max(0, e.To-e.From+1), Net: e.Net, Rebuys: e.Rebuys}
	if e.Fault != nil {
		s.Fault = e.Fault.String()
	}
	if h == nil {
		return s
	}
	r := h.Seats[c]
	s.Stack, s.Put, s.InRound, s.Folded, s.AllIn = r.Stack, r.Put, r.InRound, r.Folded, r.AllIn
	if won := h.Won(); won != nil {
		s.Won = won[c]
	}
	s.Start = r.Stack - s.Won + r.Put
	if tb.sees(c, h) {
		s.Cards = names(r.Hole[:])
	}
	if h.Showdown() && !r.Folded {
		s.Holds = h.HandName(c)
	}
	return s
}

// sees says whether the page sees chair c's cards in h: at a table only
// watched, every seat's; at a table with a person, their own, and at a
// showdown those of every seat still in.
func (tb *table) sees(c int, h *engine.RingHand) bool {
	return tb.you < 0 || c == tb.you || h.Showdown() && !h.Seats[c].Folded
}

// pots splits the chips put in into the main pot and side pots: one pot
// for each level an all-in seat still in the hand caps, each won only by
// the seats still in that put at least that much. A bet no one called is
// not in any pot: returned says whose it was and how much came back.
func pots(h *engine.RingHand) (ps []pot, returned *blind) {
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
		returned = &blind{Seat: top, Amount: extra}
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
		p := pot{Eligible: []int{}}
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

func names(cs []engine.Card) []string {
	out := make([]string, len(cs))
	for i, c := range cs {
		out[i] = c.String()
	}
	return out
}

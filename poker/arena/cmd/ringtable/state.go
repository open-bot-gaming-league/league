package main

import (
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine"
)

// state is a table as the page sees it: the hand being played, or the last
// one, for the page to play out, and each chair's running score. At a
// table only watched every hand is played whole; at a table with a person,
// a hand stops at each of their decisions, and they see only their own
// cards until a showdown.
type state struct {
	Table    string          `json:"table"`
	Seed     uint64          `json:"seed,string,omitempty"` // a decimal string; absent at a table with an owner
	Hand     int             `json:"hand"`                  // the hand, from 1; 0 before the first
	Over     bool            `json:"over"`                  // no hand is in play: before the first, or this one is finished
	Done     bool            `json:"done"`
	Stopped  string          `json:"stopped,omitempty"`  // once done: "cap", or "error"
	Reset    *int            `json:"reset,omitempty"`    // the hand after which the owner last reset the numbers (api/reset), 0 before the first; absent if never
	Owner    bool            `json:"owner,omitempty"`    // the caller owns the table: they say who holds its chairs (api/chair)
	You      *int            `json:"you,omitempty"`      // the caller's chair; absent while they hold none
	Stood    bool            `json:"stood,omitempty"`    // the owner sits in no chair (api/chair): a bot plays chair you from the next hand
	Arriving bool            `json:"arriving,omitempty"` // the owner sits down in chair you at the next hand: someone else plays it until then
	Round    int             `json:"round"`              // 0 before the flop, then 1, 2, 3
	ToAct    int             `json:"toAct"`              // the chair to act; -1 when the hand is over
	Step     int             `json:"step"`               // the actions in the hand so far: act's step
	Legal    *legal          `json:"legal,omitempty"`    // the caller's moves, on their turn only
	Waited   int             `json:"waited,omitempty"`   // seconds the table has waited for toAct's move, while it waits for a person's
	Button   int             `json:"button"`
	Blinds   []session.Blind `json:"blinds"`
	Board    []string        `json:"board"` // what was dealt: 0, 3, 4 or 5 cards
	Showdown bool            `json:"showdown"`
	Seats    []seat          `json:"seats"`
	Events   []session.Event `json:"events"`
	Pots     []session.Pot   `json:"pots"`               // the pots as the hand left them: main first, then side pots
	Returned *session.Blind  `json:"returned,omitempty"` // a bet no one called, which went back to its seat
	// Snapshot is the table as it can be restored, on an answer that changed
	// it, from a server with -snapshots only (snapshot.go). It holds the
	// seed: never for a page.
	Log      []logLine `json:"log,omitempty"` // api/state only: the hand log's last lines, oldest first (tablelog.go)
	Snapshot *snapshot `json:"snapshot,omitempty"`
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
	Off     int      `json:"off,omitempty"`   // chips moved off the table since sitting down (above the cap); in net
	Fault   string   `json:"fault,omitempty"` // why it will stand up, if it stopped
	// Loading is the name of a coach's version still loading for this
	// chair: the one sitting there, or the one to sit down next
	// (versions.go). A chair's own loading holds up the table's next move.
	Loading string  `json:"loading,omitempty"`
	Left    string  `json:"left,omitempty"` // who stopped in this chair, and why ("Mine v3 stopped: ..."), until its owner seats someone
	AI      *aiSeat `json:"ai,omitempty"`   // a chair the owner has given to an AI (seats.go)
}

// view is the table as the person in chair you sees it: their own cards,
// and their moves on their turn. you is -1 at a table only watched, where
// every seat's cards show. owner says the viewer is the table's owner, not
// an AI with a seat code: only the owner sees seat codes, and whether they
// stood up or are moving chairs. An agent sharing the owner's chair has
// the same chair, so the chair alone can't say which of them is asking.
func (tb *table) view(you int, owner bool) state {
	st := state{Table: tb.id, Seed: tb.seed, Done: tb.t.Done(), Over: true, ToAct: -1,
		Board: []string{}, Seats: []seat{}, Events: []session.Event{}, Pots: []session.Pot{}, Blinds: []session.Blind{}}
	if tb.owned {
		st.Seed, st.Owner = 0, owner
	}
	if you >= 0 {
		st.You = &you
		st.Stood = owner && tb.stood
		st.Arriving = owner && !tb.stood && tb.t.Seated(tb.you).Player != tb.me
	}
	if st.Done {
		st.Stopped = tb.t.Result().Stopped
	}
	if tb.reset != nil && tb.owned {
		st.Reset = &tb.reset.Hand
	}
	h, n := tb.t.Hand()
	st.Hand = n
	if h == nil {
		for c := range seats {
			st.Seats = append(st.Seats, tb.chair(c, nil, you, owner))
		}
		return st
	}
	st.Button, st.Showdown, st.Over, st.Round, st.Step = h.Button, h.Showdown(), h.Over(), h.Round(), len(h.Log)
	if !st.Over { // a hand is only ever seen in play at a person's decision
		st.ToAct = h.ToAct()
		st.Waited = int(tb.now().Sub(tb.since) / time.Second)
		if st.ToAct == you {
			st.Legal = legalOf(h.Legal())
		}
	}
	st.Board = session.Cards(h.Board())
	for c := range h.Seats {
		st.Seats = append(st.Seats, tb.chair(c, h, you, owner))
	}
	st.Blinds = session.Blinds(h)
	st.Events = session.Events(h)
	if st.Over {
		st.Pots, st.Returned = session.Pots(h)
	}
	return st
}

// chair is the seat in chair c, with the hand h's part if there is one,
// as the person in chair you sees it (the owner, or an AI: view).
func (tb *table) chair(c int, h *engine.RingHand, you int, owner bool) seat {
	e := tb.t.Seated(c)
	n := tb.counted(c, e)
	s := seat{Chair: c, Name: tb.name(c, you), Stack: e.Stack, Start: e.Stack, Cards: []string{},
		Hands: n.Hands, Net: n.Net, Rebuys: n.Rebuys, Off: e.Off, AI: tb.aiSeat(c, owner)}
	if e.Fault != nil {
		s.Fault = e.Fault.String()
	}
	if owner {
		s.Left = tb.left[c]
	}
	if p := e.Player.(*player); p.loading {
		s.Loading = p.name
	} else if q := tb.next[c]; q != nil && !q.closed && q.loading && q != p {
		s.Loading = q.name
	}
	if h == nil {
		return s
	}
	r := h.Seats[c]
	s.Stack, s.Put, s.InRound, s.Folded, s.AllIn = r.Stack, r.Put, r.InRound, r.Folded, r.AllIn
	if won := h.Won(); won != nil {
		s.Won = won[c]
	}
	s.Start = session.Start(h, c)
	if tb.sees(c, h, you, owner) {
		s.Cards = session.Cards(r.Hole[:])
	}
	if h.Showdown() && !r.Folded {
		s.Holds = h.HandName(c)
	}
	return s
}

// sees says whether the person in chair you sees chair c's cards in h: at
// a table only watched, every seat's; at a table with an owner, their own,
// and at a showdown those of every seat still in. The owner also sees every
// seat's cards in a hand no person plays, owner or AI (they only watch it):
// never once anyone sits, so neither they nor an agent of theirs can play
// knowing another seat's cards. An AI that has joined but not yet sat down
// (the bot in its chair finishes the hand) does not see the bot's cards.
func (tb *table) sees(c int, h *engine.RingHand, you int, owner bool) bool {
	return !tb.owned || c == you && tb.sitting(c) || h.Showdown() && !h.Seats[c].Folded || owner && !tb.people()
}

// people says whether a person, the owner or an AI, holds a chair in the
// hand in play or the last one, even one who has left it this hand.
func (tb *table) people() bool {
	for c := range seats {
		if _, ok := tb.t.Seated(c).Player.(*player).Bot.(*person); ok {
			return true
		}
	}
	return false
}

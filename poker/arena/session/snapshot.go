package session

import (
	"errors"
	"fmt"
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// DeckVersion is the version of the deal: Deck and the streams it draws
// from. Any change that changes a hand's cards bumps it, so that a table
// saved under another deal is known for what it is (Resume voids its hand
// in progress). TestDeckVersion pins the cards of the current version.
const DeckVersion = 1

// Snapshot is a table as it can be saved and resumed: everything that
// decides its cards, its draws and its numbers, but not its players, which
// a resumed table seats fresh (Resume). A hand in progress is kept as the
// moves played in it, from its opening state.
type Snapshot struct {
	Deck     int    `json:"deck"`              // the DeckVersion it was dealt under
	Seed     uint64 `json:"seed,string"`       // a decimal string: a JavaScript number cannot hold every uint64
	Hands    int    `json:"hands"`             // hands played (Result.Hands)
	Button   int    `json:"button"`            // the next hand's button, or the button of the hand in progress
	Replaced int    `json:"replaced"`          // replacements drawn so far (Config.Replace's k)
	Entries  int    `json:"entries"`           // entries sat so far: the next one's number
	Stopped  string `json:"stopped,omitempty"` // why the table ended, if it has
	// Chairs is each chair's entry, by chair.
	Chairs []ChairSnapshot `json:"chairs"`
	// Current is the hand in progress, if there is one.
	Current *HandSnapshot `json:"current,omitempty"`
}

// ChairSnapshot is the entry in a chair: its numbers since it sat down,
// and its Rand's state.
type ChairSnapshot struct {
	Entry  int    `json:"entry"` // its number among the table's entries, from 0: what names its Rand
	Rand   []byte `json:"rand"`  // its Rand's generator, as rand.PCG marshals it
	From   int    `json:"from"`
	To     int    `json:"to"`
	Stack  int    `json:"stack"` // as the hand in progress began, or after the last one
	Bought int    `json:"bought"`
	Rebuys int    `json:"rebuys"`
	Off    int    `json:"off"`
}

// HandSnapshot is a hand in progress: its opening state and the moves
// played in it, in order.
type HandSnapshot struct {
	Hand    int              `json:"hand"`
	Button  int              `json:"button"`
	Stacks  []int            `json:"stacks"` // each chair's chips as it began, before the blinds
	Actions []ActionSnapshot `json:"actions"`
}

// ActionSnapshot is a move played: its kind and, for a bet or a raise,
// the chips the seat had in the round after it (engine.RingAction.To).
type ActionSnapshot struct {
	Kind engine.ActionKind `json:"kind"`
	To   int               `json:"to,omitempty"`
}

// Snapshot is the table as it is now. Seat changes queued by Swap are not
// in it: whoever queued them queues them again on the resumed table.
func (t *Table) Snapshot() (Snapshot, error) {
	s := Snapshot{Deck: DeckVersion, Seed: t.cfg.Seed, Hands: t.res.Hands, Button: t.button, Replaced: t.replaced,
		Entries: t.entries, Chairs: make([]ChairSnapshot, len(t.chair))}
	if t.done {
		s.Stopped = t.res.Stopped
	}
	for c := range t.chair {
		e := t.entry(c)
		st, err := t.pcgs[c].MarshalBinary()
		if err != nil {
			return Snapshot{}, err
		}
		s.Chairs[c] = ChairSnapshot{Entry: t.numbers[c], Rand: st, From: e.From, To: e.To, Stack: e.Stack,
			Bought: e.Bought, Rebuys: e.Rebuys, Off: e.Off}
	}
	if h := t.hand; h != nil && !h.Over() && !t.done {
		cur := &HandSnapshot{Hand: t.k, Button: h.Button, Stacks: append([]int(nil), t.stacks...),
			Actions: make([]ActionSnapshot, len(h.Log))}
		for i, a := range h.Log {
			cur.Actions[i] = ActionSnapshot{Kind: a.Kind}
			if a.Kind == engine.ActBet {
				cur.Actions[i].To = a.To
			}
		}
		s.Current = cur
	}
	return s, nil
}

// Resume is the table s was taken of, with cfg.Players fresh in its chairs
// (cfg.Seed is s's). Its cards, its replacement draws and each chair's
// Rand go on as they would have; the players start fresh, so a player
// that keeps memory between hands has none of it. A hand in progress is
// played again from its opening state with the moves it had, none of
// them asked of a player, and waits where it waited. Dealt under another
// DeckVersion, that hand is void instead: it never happened, every
// chair's chips are as it began, and the next Advance deals the same
// hand number afresh.
func Resume(cfg Config, s Snapshot) (*Table, error) {
	cfg.Seed = s.Seed
	t, err := table(cfg)
	if err != nil {
		return nil, err
	}
	n := len(cfg.Players)
	switch {
	case len(s.Chairs) != n:
		return nil, fmt.Errorf("session: a snapshot of %d chairs for a table of %d", len(s.Chairs), n)
	case s.Hands < 0 || s.Replaced < 0 || s.Entries < n:
		return nil, fmt.Errorf("session: a snapshot of %d hands, %d replacements and %d entries", s.Hands, s.Replaced, s.Entries)
	case s.Button < 0 || s.Button >= n:
		return nil, fmt.Errorf("session: a snapshot's button %d is not a chair of %d", s.Button, n)
	}
	t.res.Hands, t.k, t.button, t.replaced, t.entries = s.Hands, s.Hands, s.Button, s.Replaced, s.Entries
	seen := map[int]bool{}
	for c, ch := range s.Chairs {
		if ch.Entry < 0 || ch.Entry >= s.Entries || seen[ch.Entry] {
			return nil, fmt.Errorf("session: chair %d's entry %d of %d (or another chair's)", c, ch.Entry, s.Entries)
		}
		seen[ch.Entry] = true
		if ch.Stack < 0 || ch.Bought < BuyIn || ch.Rebuys < 0 || ch.Off < 0 || ch.From < 1 || ch.To < ch.From-1 || ch.To > s.Hands {
			return nil, fmt.Errorf("session: chair %d's numbers %+v", c, ch)
		}
		pcg := new(rand.PCG)
		if err := pcg.UnmarshalBinary(ch.Rand); err != nil {
			return nil, fmt.Errorf("session: chair %d's Rand: %w", c, err)
		}
		t.enter(c, Entry{Chair: c, Player: cfg.Players[c], From: ch.From, To: ch.To, Stack: ch.Stack, Bought: ch.Bought,
			Rebuys: ch.Rebuys, Off: ch.Off}, ch.Entry, pcg)
	}
	t.challenger()
	if s.Stopped != "" {
		t.res.Stopped, t.done = s.Stopped, true
		if s.Stopped == StopError {
			t.err = errors.New("session: the table had stopped with an error")
		}
		return t, nil
	}
	if cur := s.Current; cur != nil {
		if err := t.resumeHand(*cur, s.Deck == DeckVersion); err != nil {
			return nil, err
		}
	}
	return t, nil
}

// resumeHand plays the hand in progress again (same, the deal it was dealt
// under), or voids it.
func (t *Table) resumeHand(cur HandSnapshot, same bool) error {
	n := len(t.chair)
	if cur.Hand != t.k+1 || cur.Button != t.button || len(cur.Stacks) != n {
		return fmt.Errorf("session: a hand in progress numbered %d, button %d, %d chairs, after %d hands with button %d",
			cur.Hand, cur.Button, len(cur.Stacks), t.k, t.button)
	}
	for c, st := range cur.Stacks {
		if st != t.entry(c).Stack || st <= 0 || st > Cap {
			return fmt.Errorf("session: chair %d began the hand in progress with %d chips, not its %d", c, st, t.entry(c).Stack)
		}
	}
	if !same {
		return nil // void: the next Advance deals hand cur.Hand under this deal
	}
	h, err := engine.NewRingHand(cur.Stacks, cur.Button, SmallBlind, BigBlind, Deck(t.cfg.Seed, cur.Hand, n))
	if err != nil {
		return err
	}
	for i, a := range cur.Actions {
		if err := h.Play(a.Kind, a.To); err != nil {
			return fmt.Errorf("session: move %d of the hand in progress: %w", i, err)
		}
	}
	if h.Over() {
		return fmt.Errorf("session: the hand in progress is over after its %d moves", len(cur.Actions))
	}
	t.hand, t.k, t.stacks = h, cur.Hand, append([]int(nil), cur.Stacks...)
	return nil
}

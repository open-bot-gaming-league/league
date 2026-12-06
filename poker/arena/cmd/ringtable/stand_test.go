package main

import (
	"errors"
	"math/rand/v2"
	"net/http"
	"slices"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The owner stands up while the table waits for their move: the move is
// checked or folded for them and the hand plays on; they still sit (and
// see their cards) to the end of it, and from the next hand a bot from the
// pool plays their chair. They keep the table: they deal its hands, which
// never wait on that chair again, and see their old chair's cards only at
// a showdown. A second stand is refused.
func TestStandUp(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	if st.Stood {
		t.Fatal("stood before standing up")
	}
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": 0}, fresh(&st))
	for st.Over { // to a hand that waits for the owner
		call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
	}
	hand := st.Hand
	if st.ToAct != 0 || st.Legal == nil {
		t.Fatalf("hand %d waits for chair %d", hand, st.ToAct)
	}
	move := pick(rand.New(rand.NewPCG(1, 1)), st.Legal) // the decision the owner stands up from
	move["table"], move["owner"], move["hand"], move["step"] = st.Table, owner, st.Hand, st.Step
	if c := call(t, ts, "POST", "/api/stand", map[string]any{"table": st.Table, "owner": owner}, fresh(&st)); c != 200 {
		t.Fatalf("stand: %d", c)
	}
	if !st.Stood || st.You == nil || *st.You != 0 || !st.Over || st.Hand != hand || st.Legal != nil {
		t.Fatalf("after standing up in hand %d: stood %v, you %v, hand %d over %v, legal %+v", hand, st.Stood, st.You, st.Hand, st.Over, st.Legal)
	}
	if st.Seats[0].Name != "You" || len(st.Seats[0].Cards) != 2 {
		t.Fatalf("the owner's chair to the end of the hand they stood up in: %q %v", st.Seats[0].Name, st.Seats[0].Cards)
	}
	if c := call(t, ts, "POST", "/api/stand", map[string]any{"table": st.Table, "owner": owner}, nil); c != http.StatusConflict {
		t.Fatalf("a second stand: %d", c)
	}
	if c := call(t, ts, "POST", "/api/act", move, nil); c != http.StatusConflict {
		t.Fatalf("a move for the decision stood up from: %d", c)
	}
	for range 8 {
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
			t.Fatalf("next after hand %d: %d", st.Hand, c)
		}
		s0 := st.Seats[0]
		if !st.Over || st.Legal != nil || !st.Stood || !slices.Contains(poolNames(), strings.TrimRight(s0.Name, " 0123456789")) {
			t.Fatalf("hand %d after standing up: over %v, legal %+v, chair 0 %q", st.Hand, st.Over, st.Legal, s0.Name)
		}
		if shows := st.Showdown && !s0.Folded; shows != (len(s0.Cards) == 2) {
			t.Fatalf("hand %d: the bot in the owner's old chair shows %v (showdown %v, folded %v)", st.Hand, s0.Cards, st.Showdown, s0.Folded)
		}
	}
}

// Standing up between hands: an AI at the table sees the owner's chair as
// "Host" until the bot sits down, and then by the bot's own name.
func TestStandUpAsAnAISeesIt(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	code := invite(t, ts, st, owner, 2)
	var j state
	call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, fresh(&j))
	if j.Seats[0].Name != host {
		t.Fatalf("the AI sees the owner as %q", j.Seats[0].Name)
	}
	if c := call(t, ts, "POST", "/api/stand", map[string]any{"table": st.Table, "owner": owner}, fresh(&st)); c != 200 {
		t.Fatalf("stand before hand 1: %d", c)
	}
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "seat": code, "hand": 0}, fresh(&j)); c != 200 {
		t.Fatalf("the AI deals hand 1: %d", c)
	}
	if name := j.Seats[0].Name; name == host || name == "You" || !slices.Contains(poolNames(), strings.TrimRight(name, " 0123456789")) {
		t.Fatalf("the AI sees the owner's old chair as %q", name)
	}
	if j.Stood {
		t.Fatal("the AI is told it stood up")
	}
}

// A bot that cannot start leaves the owner in their chair: the stand is
// refused, nothing has changed, and a later stand seats a bot that can.
func TestStandUpWhenNoBotStarts(t *testing.T) {
	s, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	s.mu.Lock()
	tb := s.tables[st.Table]
	s.mu.Unlock()
	tb.mu.Lock()
	pool := tb.pool
	tb.pool = []entrant{{Name: "Broken", Seat: func() (sdk.Bot, error) { return nil, errors.New("no sandbox") }}}
	tb.mu.Unlock()
	if c := call(t, ts, "POST", "/api/stand", map[string]any{"table": st.Table, "owner": owner}, nil); c < 500 {
		t.Fatalf("stand with no bot that starts: %d", c)
	}
	call(t, ts, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, fresh(&st))
	if st.Stood || st.Seats[0].Name != "You" {
		t.Fatalf("after a failed stand: stood %v, chair 0 %q", st.Stood, st.Seats[0].Name)
	}
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": 0}, fresh(&st))
	if st.Seats[0].Name != "You" {
		t.Fatalf("hand 1 after a failed stand: chair 0 %q", st.Seats[0].Name)
	}
	tb.mu.Lock()
	tb.pool = pool
	tb.mu.Unlock()
	if c := call(t, ts, "POST", "/api/stand", map[string]any{"table": st.Table, "owner": owner}, fresh(&st)); c != 200 || !st.Stood {
		t.Fatalf("stand again with the pool back: %d, stood %v", c, st.Stood)
	}
	for k := 0; st.Hand < 2 || !st.Over; k++ {
		if k > 4 {
			t.Fatalf("hand %d over %v: the table stopped dealing", st.Hand, st.Over)
		}
		call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
	}
	if name := st.Seats[0].Name; !slices.Contains(poolNames(), strings.TrimRight(name, " 0123456789")) {
		t.Fatalf("after the stand that worked: chair 0 %q", name)
	}
}

// Who may stand up: the owner of a table with a person, once, while the
// table goes on.
func TestStandRefusals(t *testing.T) {
	_, ts, _ := seatServer(t, 2)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	code := invite(t, ts, st, owner, 3)
	call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "AI"}, nil)
	var watched state
	call(t, ts, "POST", "/api/new", map[string]any{}, &watched)
	for _, c := range []struct {
		why  string
		body map[string]any
		want int
	}{
		{"no owner", map[string]any{"table": st.Table}, http.StatusBadRequest},
		{"a seat code", map[string]any{"table": st.Table, "seat": code}, http.StatusBadRequest},
		{"another account", map[string]any{"table": st.Table, "owner": "github:2"}, http.StatusNotFound},
		{"a table only watched", map[string]any{"table": watched.Table, "owner": owner}, http.StatusConflict},
	} {
		if got := call(t, ts, "POST", "/api/stand", c.body, nil); got != c.want {
			t.Fatalf("%s: %d, want %d", c.why, got, c.want)
		}
	}
	other := "github:9" // a table with no AI, played to its 2-hand cap
	st = openPlay(t, ts, other)
	for !st.Done {
		st = playHand(t, ts, st, other)
	}
	owner = other
	if c := call(t, ts, "POST", "/api/stand", map[string]any{"table": st.Table, "owner": owner}, nil); c != http.StatusConflict {
		t.Fatalf("stand at a table that has ended: %d", c)
	}
}

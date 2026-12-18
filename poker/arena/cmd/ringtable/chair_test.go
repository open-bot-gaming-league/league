package main

import (
	"errors"
	"math/rand/v2"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The owner stands up while the table waits for their move: the move is
// checked or folded for them and the hand plays on; they still sit (and
// see their cards) to the end of it, and from the next hand a bot from the
// pool plays their chair. They keep the table: they deal its hands, which
// never wait on that chair again; with no person left at the table they
// only watch it, and see every seat's cards. Another bot for the chair, chosen again, still leaves them
// standing.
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
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "bot"}, fresh(&st)); c != 200 {
		t.Fatalf("stand: %d", c)
	}
	if !st.Stood || st.You == nil || *st.You != 0 || !st.Over || st.Hand != hand || st.Legal != nil {
		t.Fatalf("after standing up in hand %d: stood %v, you %v, hand %d over %v, legal %+v", hand, st.Stood, st.You, st.Hand, st.Over, st.Legal)
	}
	if st.Seats[0].Name != "You" || len(st.Seats[0].Cards) != 2 {
		t.Fatalf("the owner's chair to the end of the hand they stood up in: %q %v", st.Seats[0].Name, st.Seats[0].Cards)
	}
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "bot"}, fresh(&st)); c != 200 || !st.Stood {
		t.Fatalf("another bot for the chair stood up from: %d, stood %v", c, st.Stood)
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
		for _, x := range st.Seats { // no person in the hand: the owner, only watching, sees every seat's cards
			if len(x.Cards) != 2 {
				t.Fatalf("hand %d after standing up: chair %d shows %v", st.Hand, x.Chair, x.Cards)
			}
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
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "bot"}, fresh(&st)); c != 200 {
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
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "bot"}, nil); c < 500 {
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
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "bot"}, fresh(&st)); c != 200 || !st.Stood {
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

// chairTo says who holds chair c from the next hand, as owner, and
// returns the owner's state.
func chairTo(t *testing.T, ts *httptest.Server, st state, owner string, c int, to string) state {
	t.Helper()
	var got state
	if code := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": c, "to": to}, &got); code != 200 {
		t.Fatalf("chair %d to %s: %d", c, to, code)
	}
	return got
}

// toOwnersTurn deals on, as the owner, to a hand that waits for chair you.
func toOwnersTurn(t *testing.T, ts *httptest.Server, st state, owner string, you int) state {
	t.Helper()
	for k := 0; st.Over || st.ToAct != you; k++ {
		if k > 60 {
			t.Fatalf("chair %d never came to act", you)
		}
		if st.Over {
			call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
			continue
		}
		m := map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand, "step": st.Step, "kind": "fold"}
		if st.Legal.Check {
			m["kind"] = "check"
		}
		call(t, ts, "POST", "/api/act", m, fresh(&st))
	}
	return st
}

// The owner moves to a bot's chair while the table waits for their move:
// it is checked or folded for them, and they keep their old chair's cards
// to the end of the hand while the new chair's bot plays it out. From the
// next hand they sit in the new chair, seeing its cards and acting for
// it, and a bot from the pool plays the old one. Back to the old chair
// works the same way.
func TestOwnerTakesAnotherChair(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := toOwnersTurn(t, ts, openPlay(t, ts, owner), owner, 0)
	hand, bot := st.Hand, st.Seats[3].Name
	st = chairTo(t, ts, st, owner, 3, "me")
	if st.You == nil || *st.You != 3 || st.Stood || !st.Arriving || st.Legal != nil || st.Hand != hand || !st.Over && st.ToAct == 0 {
		t.Fatalf("after moving in hand %d: you %v stood %v legal %+v hand %d toAct %d", hand, st.You, st.Stood, st.Legal, st.Hand, st.ToAct)
	}
	// No one at the table waits to be asked now: the bots play the hand out.
	if !st.Over || st.Seats[3].Name != bot || !st.Showdown && len(st.Seats[3].Cards) != 0 {
		t.Fatalf("hand %d after the owner moved: over %v, chair 3 %q %v", st.Hand, st.Over, st.Seats[3].Name, st.Seats[3].Cards)
	}
	st = toOwnersTurn(t, ts, st, owner, 3)
	if st.Seats[3].Name != "You" || len(st.Seats[3].Cards) != 2 || st.Legal == nil || st.Arriving {
		t.Fatalf("hand %d in chair 3: %q %v legal %+v", st.Hand, st.Seats[3].Name, st.Seats[3].Cards, st.Legal)
	}
	if n := st.Seats[0].Name; n == "You" || !slices.Contains(poolNames(), strings.TrimRight(n, " 0123456789")) {
		t.Fatalf("the owner's old chair in hand %d: %q", st.Hand, n)
	}
	st = chairTo(t, ts, st, owner, 0, "me")
	st = toOwnersTurn(t, ts, st, owner, 0)
	if *st.You != 0 || st.Seats[0].Name != "You" || st.Seats[3].Name == "You" {
		t.Fatalf("back in chair 0 in hand %d: you %d, %q, chair 3 %q", st.Hand, *st.You, st.Seats[0].Name, st.Seats[3].Name)
	}
}

// The owner moves to chair 3 and, before the next hand seats them there,
// on to chair 5: chair 3 keeps the bot that sat in it all along (they
// never sat down there, so nothing of theirs is left to fill), and they
// sit in chair 5 from the next hand.
func TestOwnerMovesOnBeforeArriving(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := toOwnersTurn(t, ts, openPlay(t, ts, owner), owner, 0)
	bot3 := st.Seats[3].Name
	st = chairTo(t, ts, st, owner, 3, "me")
	if !st.Arriving || *st.You != 3 {
		t.Fatalf("after moving to chair 3: arriving %v, you %d", st.Arriving, *st.You)
	}
	st = chairTo(t, ts, st, owner, 5, "me")
	if !st.Arriving || *st.You != 5 || st.Seats[3].Name != bot3 {
		t.Fatalf("after moving on to chair 5: arriving %v, you %d, chair 3 %q", st.Arriving, *st.You, st.Seats[3].Name)
	}
	st = toOwnersTurn(t, ts, st, owner, 5)
	if st.Seats[5].Name != "You" || st.Seats[3].Name != bot3 {
		t.Fatalf("hand %d: chair 5 %q, chair 3 %q (was %q)", st.Hand, st.Seats[5].Name, st.Seats[3].Name, bot3)
	}
	if n := st.Seats[0].Name; n == "You" || !slices.Contains(poolNames(), strings.TrimRight(n, " 0123456789")) {
		t.Fatalf("the owner's first chair in hand %d: %q", st.Hand, n)
	}
}

// Standing up and sitting back down in the same hand: nothing changes at
// the next hand. After a bot has sat down there, sitting back down takes
// the chair from the next hand.
func TestOwnerSitsBackDown(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	st = chairTo(t, ts, st, owner, 0, "bot")
	if !st.Stood {
		t.Fatal("not stood up")
	}
	st = chairTo(t, ts, st, owner, 0, "me")
	if st.Stood {
		t.Fatal("still stood up after sitting back down")
	}
	st = toOwnersTurn(t, ts, st, owner, 0)
	if st.Seats[0].Name != "You" {
		t.Fatalf("hand %d: chair 0 %q", st.Hand, st.Seats[0].Name)
	}
	st = chairTo(t, ts, st, owner, 0, "bot")
	st = playHand(t, ts, st, owner)
	st = playHand(t, ts, st, owner)
	if st.Seats[0].Name == "You" || !st.Stood {
		t.Fatalf("hand %d after standing up: chair 0 %q", st.Hand, st.Seats[0].Name)
	}
	st = chairTo(t, ts, st, owner, 0, "me")
	st = toOwnersTurn(t, ts, st, owner, 0)
	if st.Seats[0].Name != "You" || st.Stood || len(st.Seats[0].Cards) != 2 {
		t.Fatalf("hand %d after sitting back down: %q stood %v", st.Hand, st.Seats[0].Name, st.Stood)
	}
}

// A bot chosen by name sits down at the next hand; a random one is drawn
// from the pool.
func TestChairToABotByName(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	for c := 1; c < seats; c++ {
		st = chairTo(t, ts, st, owner, c, "bot:Caller")
	}
	st = playHand(t, ts, st, owner)
	for c := 1; c < seats; c++ {
		if n := st.Seats[c].Name; strings.TrimRight(n, " 0123456789") != "Caller" {
			t.Fatalf("chair %d in hand %d: %q", c, st.Hand, n)
		}
	}
	st = chairTo(t, ts, st, owner, 0, "bot:Random")
	st = playHand(t, ts, st, owner)
	if n := st.Seats[0].Name; strings.TrimRight(n, " 0123456789") != "Random" || !st.Stood {
		t.Fatalf("the owner's chair in hand %d: %q", st.Hand, n)
	}
}

// Both: the owner shares their chair with an agent. The agent joins at
// once (no hand to wait for), sees the chair's cards and may move for it,
// as the owner still may. The owner's chair reads "You" until the agent
// has acted, then "You & <its name>"; to anyone else it is "Host". The
// owner taking the chair back to themselves alone kills the code and
// leaves them sitting.
func TestBothShareTheOwnersChair(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	other := invite(t, ts, st, owner, 4)
	st = chairTo(t, ts, st, owner, 0, "both")
	a := st.Seats[0].AI
	if a == nil || a.Status != "invited" || !strings.HasPrefix(a.Code, "seat_") || st.Stood || st.Seats[0].Name != "You" {
		t.Fatalf("after both: %+v stood %v %q", a, st.Stood, st.Seats[0].Name)
	}
	code := a.Code
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "both"}, nil); c != http.StatusConflict {
		t.Fatalf("both twice: %d", c)
	}
	var j state
	if c := call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, fresh(&j)); c != 200 || *j.You != 0 || j.Seats[0].AI.Status != "seated" {
		t.Fatalf("join the owner's chair: %d you %v %+v", c, j.You, j.Seats[0].AI)
	}
	st = toOwnersTurn(t, ts, st, owner, 0)
	call(t, ts, "POST", "/api/join", map[string]any{"seat": other, "name": "Other"}, nil) // it sits down next hand
	if st.Seats[0].Name != "You" {
		t.Fatalf("before the agent acts: %q", st.Seats[0].Name)
	}
	j, _ = (as{code: code}).state(t, ts, st.Table)
	if j.Legal == nil || len(j.Seats[0].Cards) != 2 || j.Stood {
		t.Fatalf("the agent at the shared chair: legal %+v cards %v", j.Legal, j.Seats[0].Cards)
	}
	m := map[string]any{"table": st.Table, "seat": code, "hand": j.Hand, "step": j.Step, "kind": "fold"}
	if j.Legal.Check {
		m["kind"] = "check"
	}
	if c := call(t, ts, "POST", "/api/act", m, fresh(&j)); c != 200 {
		t.Fatalf("the agent's move: %d", c)
	}
	st, _ = (as{owner: owner}).state(t, ts, st.Table)
	if st.Seats[0].Name != "You & Claude" || j.Seats[0].Name != "You & Claude" {
		t.Fatalf("after the agent acts: owner sees %q, agent sees %q", st.Seats[0].Name, j.Seats[0].Name)
	}
	if o, _ := (as{code: other}).state(t, ts, st.Table); o.Seats[0].Name != host {
		t.Fatalf("another AI sees the shared chair as %q", o.Seats[0].Name)
	}
	st = chairTo(t, ts, st, owner, 0, "me")
	if st.Seats[0].AI != nil || st.Seats[0].Name != "You" || st.Stood {
		t.Fatalf("after taking the chair back alone: %+v %q stood %v", st.Seats[0].AI, st.Seats[0].Name, st.Stood)
	}
	if _, c := (as{code: code}).state(t, ts, st.Table); c != http.StatusNotFound {
		t.Fatalf("the shared chair's code after it was taken back: %d", c)
	}
	st = toOwnersTurn(t, ts, st, owner, 0)
	if st.Legal == nil || len(st.Seats[0].Cards) != 2 {
		t.Fatalf("the owner after the agent left: legal %+v", st.Legal)
	}
}

// Both at a bot's chair: the owner moves there and shares it with an agent
// from the next hand. An agent can't be given the owner's chair while they
// stand.
func TestBothAtAnotherChair(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	st = chairTo(t, ts, st, owner, 2, "both")
	if *st.You != 2 || st.Seats[2].AI == nil || st.Seats[2].AI.Status != "invited" {
		t.Fatalf("after both at chair 2: you %d %+v", *st.You, st.Seats[2].AI)
	}
	code := st.Seats[2].AI.Code
	call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "GPT"}, nil)
	st = toOwnersTurn(t, ts, st, owner, 2)
	if st.Seats[2].Name != "You" || st.Seats[0].Name == "You" || st.Seats[2].AI.Status != "seated" {
		t.Fatalf("hand %d: chair 2 %q %+v, chair 0 %q", st.Hand, st.Seats[2].Name, st.Seats[2].AI, st.Seats[0].Name)
	}
	st = chairTo(t, ts, st, owner, 2, "bot")
	if _, c := (as{code: code}).state(t, ts, st.Table); c != http.StatusNotFound || !st.Stood {
		t.Fatalf("after standing up from the shared chair: code %d, stood %v", c, st.Stood)
	}
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 2, "to": "agent"}, nil); c != http.StatusConflict {
		t.Fatalf("an agent for the owner's chair while they stand: %d", c)
	}
}

// Both, before the agent joins: the owner still sits, sees their cards
// and moves.
func TestBothBeforeTheAgentJoins(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := chairTo(t, ts, openPlay(t, ts, owner), owner, 0, "both")
	st = toOwnersTurn(t, ts, st, owner, 0)
	if st.Legal == nil || len(st.Seats[0].Cards) != 2 || st.Seats[0].Name != "You" || st.Seats[0].AI.Status != "invited" {
		t.Fatalf("hand %d with the agent invited: legal %+v cards %v %q %+v", st.Hand, st.Legal, st.Seats[0].Cards, st.Seats[0].Name, st.Seats[0].AI)
	}
}

// counted is a bot that counts its closes.
type counted struct {
	sdk.Bot
	closed *int
}

func (c counted) Close() error { *c.closed++; return nil }

// A bot queued for a chair and replaced before it sat down is closed: its
// sandbox is freed then, not when the table closes.
func TestAQueuedBotReplacedIsClosed(t *testing.T) {
	s, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	s.mu.Lock()
	tb := s.tables[st.Table]
	s.mu.Unlock()
	closed := 0
	tb.mu.Lock()
	tb.pool = append(tb.pool, entrant{Name: "Counted", Seat: func() (sdk.Bot, error) { return counted{session.Caller{}, &closed}, nil }})
	tb.mu.Unlock()
	for range 3 {
		st = chairTo(t, ts, st, owner, 1, "bot:Counted")
	}
	if closed != 2 {
		t.Fatalf("closed %d of the 2 bots queued and replaced", closed)
	}
	st = playHand(t, ts, st, owner)
	if n := st.Seats[1].Name; strings.TrimRight(n, " 0123456789") != "Counted" || closed != 2 {
		t.Fatalf("hand %d: chair 1 %q, closed %d", st.Hand, n, closed)
	}
}

// An AI at the table sees the owner as "Host" in the chair they are
// leaving and, from the next hand, in the one they moved to.
func TestOwnerMovesAsAnAISeesIt(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	code := invite(t, ts, st, owner, 4)
	call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, nil)
	bot := st.Seats[2].Name
	st = chairTo(t, ts, st, owner, 2, "me")
	j, _ := (as{code: code}).state(t, ts, st.Table)
	if j.Seats[0].Name != host || j.Seats[2].Name != bot {
		t.Fatalf("before the next hand the AI sees chair 0 %q, chair 2 %q", j.Seats[0].Name, j.Seats[2].Name)
	}
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "seat": code, "hand": 0}, fresh(&j))
	if n := j.Seats[0].Name; n == host || n == "You" || j.Seats[2].Name != host {
		t.Fatalf("hand 1: the AI sees chair 0 %q, chair 2 %q", n, j.Seats[2].Name)
	}
}

// An agent sharing the owner's chair has the owner's chair, not the
// owner's authority: its state carries no seat code (its own, or another
// chair's still waiting to be joined), and nothing of the owner's moving
// or standing; the owner's state carries the codes.
func TestASharedChairsAgentSeesNoCodes(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	st = chairTo(t, ts, st, owner, 2, "both") // the owner moves to chair 2 and shares it
	code := st.Seats[2].AI.Code
	other := invite(t, ts, st, owner, 4)
	noCodes := func(why string, s state) {
		t.Helper()
		for c, x := range s.Seats {
			if x.AI != nil && (x.AI.Code != "" || x.AI.Expires != 0) {
				t.Fatalf("%s: chair %d's AI shows %+v", why, c, x.AI)
			}
		}
		if s.Stood || s.Arriving {
			t.Fatalf("%s: stood %v, arriving %v", why, s.Stood, s.Arriving)
		}
	}
	var j state
	if c := call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, fresh(&j)); c != 200 || *j.You != 2 {
		t.Fatalf("join: %d", c)
	}
	noCodes("the agent's join", j)
	j, _ = (as{code: code}).state(t, ts, st.Table)
	noCodes("the agent's state", j)
	st, _ = (as{owner: owner}).state(t, ts, st.Table)
	if st.Seats[4].AI == nil || st.Seats[4].AI.Code != other || !st.Arriving {
		t.Fatalf("the owner's state: chair 4 %+v, arriving %v", st.Seats[4].AI, st.Arriving)
	}
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "seat": code, "hand": 0}, fresh(&j))
	noCodes("the agent's next", j)
	st, _ = (as{owner: owner}).state(t, ts, st.Table)
	st = toOwnersTurn(t, ts, st, owner, 2)
	j, _ = (as{code: code}).state(t, ts, st.Table)
	m := map[string]any{"table": st.Table, "seat": code, "hand": j.Hand, "step": j.Step, "kind": "fold"}
	if j.Legal.Check {
		m["kind"] = "check"
	}
	if c := call(t, ts, "POST", "/api/act", m, fresh(&j)); c != 200 {
		t.Fatalf("the agent's move: %d", c)
	}
	noCodes("the agent's act", j)
}

// An owner who sits in no chair, with an agent in one: they see no seat's
// cards but at a showdown (the agent's neither); with no person at the
// table they would see every seat's.
func TestAnOwnerWatchingTheirAgentSeesNoCards(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "bot"}, fresh(&st)); c != 200 || !st.Stood {
		t.Fatalf("stand: %d, stood %v", c, st.Stood)
	}
	code := invite(t, ts, st, owner, 2)
	var j state
	if c := call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, fresh(&j)); c != 200 {
		t.Fatalf("join: %d", c)
	}
	seen := 0
	for range 6 {
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
			t.Fatalf("next: %d", c)
		}
		for !st.Over { // the agent's turn: the owner sees the hand in play
			for _, x := range st.Seats {
				if len(x.Cards) != 0 {
					t.Fatalf("hand %d in play: the owner sees chair %d's %v", st.Hand, x.Chair, x.Cards)
				}
			}
			seen++
			var a state
			call(t, ts, "GET", "/api/state?table="+st.Table+"&seat="+code, nil, fresh(&a))
			if len(a.Seats[2].Cards) != 2 {
				t.Fatalf("the agent doesn't see its own cards: %v", a.Seats[2].Cards)
			}
			mv := pick(rand.New(rand.NewPCG(uint64(st.Hand), 1)), a.Legal)
			mv["table"], mv["seat"], mv["hand"], mv["step"] = a.Table, code, a.Hand, a.Step
			call(t, ts, "POST", "/api/act", mv, fresh(&st))
			call(t, ts, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, fresh(&st))
		}
		for _, x := range st.Seats {
			if len(x.Cards) != 0 && !(st.Showdown && !x.Folded) {
				t.Fatalf("hand %d over: the owner sees chair %d's %v", st.Hand, x.Chair, x.Cards)
			}
		}
	}
	if seen == 0 {
		t.Fatal("no hand waited on the agent")
	}
}

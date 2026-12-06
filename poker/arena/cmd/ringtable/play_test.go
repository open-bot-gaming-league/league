package main

import (
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// post sends body to path as it is, and answers the status.
func post(t *testing.T, ts *httptest.Server, path, body string) int {
	t.Helper()
	res, err := http.Post(ts.URL+path, "application/json", strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	res.Body.Close()
	return res.StatusCode
}

// openPlay opens a table the person plays at, as owner.
func openPlay(t *testing.T, ts *httptest.Server, owner string) state {
	t.Helper()
	var st state
	if c := call(t, ts, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st); c != 200 {
		t.Fatalf("new play table: %d", c)
	}
	return st
}

// playServer is a server whose tables draw their seeds from a fixed
// stream, so a test replays.
func playServer(t *testing.T, hands int) (*server, *httptest.Server) {
	s := newServer(pool(), hands, 4, time.Hour)
	r := rand.New(rand.NewPCG(1, 2))
	s.seed = func() uint64 { return r.Uint64() | 1 }
	return s, serve(t, s)
}

// pick is a legal move at random: each kind open, and for a wager the
// least, the most or a size between.
func pick(r *rand.Rand, l *legal) map[string]any {
	var ms []map[string]any
	if l.Fold {
		ms = append(ms, map[string]any{"kind": "fold"})
	}
	if l.Check {
		ms = append(ms, map[string]any{"kind": "check"})
	}
	if l.Call > 0 {
		ms = append(ms, map[string]any{"kind": "call"}, map[string]any{"kind": "call", "amount": l.Call})
	}
	if l.Wager != "" {
		ms = append(ms, map[string]any{"kind": l.Wager, "amount": l.MinTo}, map[string]any{"kind": "allin"},
			map[string]any{"kind": "raise", "amount": l.MinTo + r.IntN(l.MaxTo-l.MinTo+1)})
	}
	return ms[r.IntN(len(ms))]
}

// A table with a person: hands stop at each of their decisions, with their
// legal moves; they see their own cards and no one else's until a
// showdown, where they see every seat's still in; the seed is never shown;
// the chips add up; and the score counts them like any seat.
func TestPlayTable(t *testing.T) {
	_, ts := playServer(t, 60)
	st := openPlay(t, ts, "ann")
	if st.You == nil || *st.You != 0 || st.Seats[0].Name != "You" || st.Seed != 0 || !st.Over || st.Hand != 0 {
		t.Fatalf("a new play table: you %v, chair 0 %q, seed %d, over %v, hand %d", st.You, st.Seats[0].Name, st.Seed, st.Over, st.Hand)
	}
	r := rand.New(rand.NewPCG(3, 4))
	decisions, showdowns := 0, 0
	left, prev := 0, []seat(nil) // the nets of bots that went bust and stood up
	for !st.Done {
		var next state
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": "ann", "hand": st.Hand}, &next); c != 200 {
			t.Fatalf("next after hand %d: %d", st.Hand, c)
		}
		st = next
		for c := range prev {
			if st.Seats[c].Name != prev[c].Name {
				left += prev[c].Net
			}
		}
		for !st.Over {
			checkSight(t, st)
			if st.ToAct != 0 || st.Legal == nil || st.Step != len(st.Events) {
				t.Fatalf("hand %d stopped at chair %d, step %d of %d events, legal %+v", st.Hand, st.ToAct, st.Step, len(st.Events), st.Legal)
			}
			m := pick(r, st.Legal)
			m["table"], m["owner"], m["hand"], m["step"] = st.Table, "ann", st.Hand, st.Step
			var after state
			if c := call(t, ts, "POST", "/api/act", m, &after); c != 200 {
				t.Fatalf("hand %d: move %v: %d", st.Hand, m, c)
			}
			if after.Hand != st.Hand || len(after.Events) <= len(st.Events) || after.Events[len(st.Events)].Seat != 0 {
				t.Fatalf("hand %d: the move %v was not played first", st.Hand, m)
			}
			decisions++
			st = after
		}
		checkSight(t, st)
		if st.Legal != nil || st.ToAct != -1 {
			t.Fatalf("hand %d is over with legal %+v, to act %d", st.Hand, st.Legal, st.ToAct)
		}
		if st.Showdown {
			showdowns++
		}
		for i := range st.Seats { // checkHand reads the cards; it checks the chips
			st.Seats[i].Cards = []string{"", ""}
		}
		checkHand(t, st)
		prev = st.Seats
	}
	if st.Hand != 60 || st.Stopped != "cap" || decisions < 60 || showdowns == 0 {
		t.Fatalf("the table ended at hand %d (%q) after %d decisions and %d showdowns", st.Hand, st.Stopped, decisions, showdowns)
	}
	sum := left
	for _, s := range st.Seats {
		sum += s.Net
	}
	if sum != 0 || st.Seats[0].Hands != 60 {
		t.Fatalf("the seats' nets add to %d; the person played %d hands", sum, st.Seats[0].Hands)
	}
	raw := map[string]any{}
	resp, err := http.Get(ts.URL + "/api/state?table=" + st.Table + "&owner=ann")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	json.NewDecoder(resp.Body).Decode(&raw)
	if _, ok := raw["seed"]; ok {
		t.Fatalf("a play table's state shows its seed: %v", raw["seed"])
	}
}

// checkSight checks what the person sees: their own cards always; another
// seat's only at a showdown, and only if it is still in.
func checkSight(t *testing.T, st state) {
	t.Helper()
	for c, s := range st.Seats {
		want := c == 0 || st.Showdown && !s.Folded
		if got := len(s.Cards) == 2; got != want || !want && len(s.Cards) != 0 {
			t.Fatalf("hand %d (showdown %v): chair %d (folded %v) shows %v", st.Hand, st.Showdown, c, s.Folded, s.Cards)
		}
	}
}

// What a table with a person refuses: a seed of the person's choosing, a
// move for a decision not waiting, an illegal move (which changes
// nothing), a next while a hand is in play, a move at a table only
// watched, and anyone but its owner; a table only watched is anyone's to
// watch.
func TestPlayRefusals(t *testing.T) {
	_, ts := playServer(t, 100)
	if c := call(t, ts, "POST", "/api/new", map[string]any{"play": true, "seed": "7"}, nil); c != http.StatusBadRequest {
		t.Fatalf("a play table with a chosen seed: %d", c)
	}
	st := openPlay(t, ts, "ann")
	for st.Over { // to a hand that waits for the person
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": "ann", "hand": st.Hand}, &st); c != 200 {
			t.Fatalf("next: %d", c)
		}
	}
	at := func(m map[string]any) map[string]any {
		m["table"], m["owner"], m["hand"], m["step"] = st.Table, "ann", st.Hand, st.Step
		return m
	}
	l := st.Legal
	illegal := []map[string]any{
		{"kind": "raise", "amount": l.MaxTo + 1},
		{"kind": "call", "amount": l.Call + 1},
		{"kind": "fold", "amount": 5},
		{"kind": "bet"},
		{"kind": "shove"},
		{},
	}
	if l.Wager != "" && l.MinTo > l.Call+st.Seats[0].InRound+1 {
		illegal = append(illegal, map[string]any{"kind": "raise", "amount": l.MinTo - 1})
	}
	if !l.Check {
		illegal = append(illegal, map[string]any{"kind": "check"})
	}
	for _, m := range illegal {
		if c := call(t, ts, "POST", "/api/act", at(m), nil); c != http.StatusBadRequest {
			t.Fatalf("illegal %v: %d", m, c)
		}
	}
	var same state
	call(t, ts, "GET", "/api/state?table="+st.Table+"&owner=ann", nil, &same)
	if same.Step != st.Step || same.Hand != st.Hand || same.Legal == nil {
		t.Fatalf("an illegal move changed the hand: step %d -> %d", st.Step, same.Step)
	}
	stale := at(pick(rand.New(rand.NewPCG(1, 1)), l))
	stale["step"] = st.Step + 1
	if c := call(t, ts, "POST", "/api/act", stale, nil); c != http.StatusConflict {
		t.Fatalf("a move for a later step: %d", c)
	}
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": "ann", "hand": st.Hand}, nil); c != http.StatusConflict {
		t.Fatalf("next while the hand waits for the person: %d", c)
	}
	for _, owner := range []string{"", "bob"} {
		if c := call(t, ts, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, nil); c != http.StatusNotFound {
			t.Fatalf("state for owner %q: %d", owner, c)
		}
		m := at(map[string]any{"kind": "call"})
		m["owner"] = owner
		if c := call(t, ts, "POST", "/api/act", m, nil); c != http.StatusNotFound {
			t.Fatalf("act for owner %q: %d", owner, c)
		}
	}
	// A field in another spelling is refused, so a second spelling of the
	// owner cannot stand in for the first: Go's decoder would take "Owner"
	// for "owner", and the last would win.
	for _, m := range []map[string]any{
		{"table": st.Table, "owner": "mal", "Owner": "ann", "hand": st.Hand},
		{"table": st.Table, "OWNER": "ann", "hand": st.Hand},
		{"Table": st.Table, "owner": "ann", "hand": st.Hand},
	} {
		if c := call(t, ts, "POST", "/api/next", m, nil); c != http.StatusBadRequest {
			t.Fatalf("next with %v: %d", m, c)
		}
		m["step"], m["kind"] = st.Step, "call"
		if c := call(t, ts, "POST", "/api/act", m, nil); c != http.StatusBadRequest {
			t.Fatalf("act with %v: %d", m, c)
		}
	}
	// A key given twice is refused too: Go's decoder would keep the last.
	for _, path := range []string{"/api/next", "/api/act"} {
		dup := (fmt.Sprintf(`{"table":%q,"owner":"mal","owner":"ann","hand":%d,"step":%d,"kind":"call"}`, st.Table, st.Hand, st.Step))
		if path == "/api/next" {
			dup = (fmt.Sprintf(`{"table":%q,"owner":"mal","owner":"ann","hand":%d}`, st.Table, st.Hand))
		}
		if c := post(t, ts, path, dup); c != http.StatusBadRequest {
			t.Fatalf("%s with owner twice: %d", path, c)
		}
	}
	for _, bad := range []string{`[]`, `{"hand":1}{}`, `{"hand":`} {
		if c := post(t, ts, "/api/next", bad); c != http.StatusBadRequest {
			t.Fatalf("next with %s: %d", bad, c)
		}
	}
	move := at(pick(rand.New(rand.NewPCG(1, 1)), l))
	if c := call(t, ts, "POST", "/api/act", move, nil); c != 200 {
		t.Fatalf("a legal move: %d", c)
	}
	if c := call(t, ts, "POST", "/api/act", move, nil); c != http.StatusConflict {
		t.Fatalf("the same move again: %d", c)
	}
	watch := open(t, ts, 3)
	if c := call(t, ts, "POST", "/api/act", map[string]any{"table": watch.Table, "hand": 0, "step": 0, "kind": "check"}, nil); c != http.StatusConflict {
		t.Fatalf("a move at a table only watched: %d", c)
	}
	var w state
	if c := call(t, ts, "GET", "/api/state?table="+watch.Table+"&owner=bob", nil, &w); c != 200 || w.Table != watch.Table {
		t.Fatalf("a table only watched, asked for by anyone: %d", c)
	}
}

// Were the table ever to ask the person's seat for a move, it would check,
// or fold when it faces a bet: a passive move that is always legal.
func TestPersonChecksOrFolds(t *testing.T) {
	check := sdk.State{Legal: sdk.Legal{Check: true, MinTo: 200, MaxTo: 1000}}
	fold := sdk.State{Legal: sdk.Legal{Fold: true, Call: 100, MinTo: 300, MaxTo: 1000}}
	if a := (&person{}).Act(check); a.Kind != sdk.Check {
		t.Fatalf("with nothing to call: %v", a)
	}
	if a := (&person{}).Act(fold); a.Kind != sdk.Fold {
		t.Fatalf("facing a bet: %v", a)
	}
}

// An owner has one play table, which a request names by naming no table:
// a new one lets go of the last, and someone else, or no one, has none.
func TestOwnersPlayTable(t *testing.T) {
	s, ts := playServer(t, 100)
	clock := time.Unix(0, 0)
	s.now = func() time.Time { return clock }
	a := openPlay(t, ts, "ann")
	var st state
	if c := call(t, ts, "GET", "/api/state?owner=ann", nil, &st); c != 200 || st.Table != a.Table {
		t.Fatalf("ann's play table by no id: %d, %q (want %q)", c, st.Table, a.Table)
	}
	if c := call(t, ts, "POST", "/api/next", map[string]any{"owner": "ann", "hand": 0}, &st); c != 200 || st.Table != a.Table || st.Hand != 1 {
		t.Fatalf("next on ann's play table by no id: %d, hand %d", c, st.Hand)
	}
	if !st.Over {
		m := pick(rand.New(rand.NewPCG(5, 5)), st.Legal)
		m["owner"], m["hand"], m["step"] = "ann", st.Hand, st.Step
		if c := call(t, ts, "POST", "/api/act", m, &st); c != 200 || st.Table != a.Table {
			t.Fatalf("act on ann's play table by no id: %d", c)
		}
	}
	var in info
	if c := call(t, ts, "GET", "/api/info?owner=ann", nil, &in); c != 200 || in.Mine != a.Table {
		t.Fatalf("info names ann's play table: %d, %q", c, in.Mine)
	}
	if in = (info{}); call(t, ts, "GET", "/api/info?owner=bob", nil, &in) != 200 || in.Mine != "" {
		t.Fatalf("info for bob, who has no play table: %q", in.Mine)
	}
	watch := open(t, ts, 5) // a table only watched is no one's play table
	b := openPlay(t, ts, "ann")
	if c := call(t, ts, "GET", "/api/state?owner=ann&table="+a.Table, nil, nil); c != http.StatusNotFound {
		t.Fatalf("ann's last play table, after she opened another: %d", c)
	}
	if c := call(t, ts, "GET", "/api/state?owner=ann", nil, &st); c != 200 || st.Table != b.Table {
		t.Fatalf("ann's play table is the new one: %d, %q", c, st.Table)
	}
	if c := call(t, ts, "GET", "/api/state?table="+watch.Table, nil, nil); c != 200 {
		t.Fatalf("the watched table, after ann's new play table: %d", c)
	}
	for _, q := range []string{"owner=bob", "", "owner="} {
		if c := call(t, ts, "GET", "/api/state?"+q, nil, nil); c != http.StatusNotFound {
			t.Fatalf("no table, %q: %d", q, c)
		}
	}
	clock = clock.Add(2 * time.Hour) // ann's table idles out when the next opens
	openPlay(t, ts, "bob")
	if c := call(t, ts, "GET", "/api/state?owner=ann", nil, nil); c != http.StatusNotFound {
		t.Fatalf("ann's play table after it idled out: %d", c)
	}
	if in = (info{}); call(t, ts, "GET", "/api/info?owner=ann", nil, &in) != 200 || in.Mine != "" {
		t.Fatalf("info for ann after her table idled out: %q", in.Mine)
	}
	if _, ok := s.mine["ann"]; ok {
		t.Fatal("the server still holds ann's claim to a table it let go")
	}
}

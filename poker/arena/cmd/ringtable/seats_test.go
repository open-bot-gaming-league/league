package main

import (
	"fmt"
	"math/rand/v2"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"
)

// as is who a request is from: the owner, or the holder of a seat code.
type as struct{ owner, code string }

// with is m with the caller's identity added.
func (w as) with(m map[string]any) map[string]any {
	if w.code != "" {
		m["seat"] = w.code
	} else {
		m["owner"] = w.owner
	}
	return m
}

func (w as) state(t *testing.T, ts *httptest.Server, table string) (state, int) {
	t.Helper()
	q := "owner=" + w.owner
	if w.code != "" {
		q = "seat=" + w.code
	}
	var st state
	c := call(t, ts, "GET", "/api/state?table="+table+"&"+q, nil, &st)
	return st, c
}

// fresh empties st for a call to decode into: the decoder leaves a field
// the answer omits as it was.
func fresh(st *state) *state {
	*st = state{}
	return st
}

// seatServer is a play server with a clock the test moves.
func seatServer(t *testing.T, hands int) (*server, *httptest.Server, *time.Time) {
	s, ts := playServer(t, hands)
	clock := time.Unix(1_700_000_000, 0)
	s.now = func() time.Time { return clock }
	return s, ts, &clock
}

// invite gives chair to an AI as owner and returns the code from the
// owner's state.
func invite(t *testing.T, ts *httptest.Server, st state, owner string, chair int) string {
	t.Helper()
	var got state
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": chair, "to": "agent"}, fresh(&got)); c != 200 {
		t.Fatalf("seat chair %d: %d", chair, c)
	}
	a := got.Seats[chair].AI
	if a == nil || a.Status != "invited" || !strings.HasPrefix(a.Code, "seat_") || a.Expires != 3600 {
		t.Fatalf("chair %d after seat: %+v", chair, a)
	}
	return a.Code
}

// sight checks that the person in chair you sees their own cards (once
// they sit there) and no other seat's but at a showdown.
func sight(t *testing.T, st state, you int, sitting bool) {
	t.Helper()
	if st.You == nil || *st.You != you {
		t.Fatalf("hand %d: you %v, want %d", st.Hand, st.You, you)
	}
	if st.Hand == 0 {
		return
	}
	for c, s := range st.Seats {
		want := c == you && sitting || st.Showdown && !s.Folded
		if got := len(s.Cards) == 2; got != want || !want && len(s.Cards) != 0 {
			t.Fatalf("chair %d's view, hand %d (showdown %v): chair %d shows %v", you, st.Hand, st.Showdown, c, s.Cards)
		}
	}
	if st.Legal != nil && st.ToAct != you {
		t.Fatalf("chair %d sees moves for chair %d's turn", you, st.ToAct)
	}
}

// Several AIs at one table with its owner: each joins with its own seat
// code and sits down at the next hand, under the name it gave; each acts
// only for its own chair and sees only its own cards; any of them, or the
// owner, deals the next hand; a move for another chair's turn, a stale
// one, or one naming another table is refused.
func TestSeatCodes(t *testing.T) {
	s, ts, _ := seatServer(t, 30)
	_ = s
	owner := "github:1"
	st := openPlay(t, ts, owner)
	codes := map[int]string{2: invite(t, ts, st, owner, 2), 4: invite(t, ts, st, owner, 4)}
	if codes[2] == codes[4] {
		t.Fatal("two chairs, one code")
	}
	// The codes do nothing before they join.
	for _, code := range codes {
		if _, c := (as{code: code}).state(t, ts, st.Table); c != http.StatusConflict {
			t.Fatalf("state before join: %d", c)
		}
	}
	// Hand 1 starts before they join: the bots play it out.
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": 0}, fresh(&st)); c != 200 {
		t.Fatalf("next: %d", c)
	}
	names := map[int]string{2: "Claude", 4: "ChatGPT"}
	for chair, code := range codes {
		var j state
		if c := call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "  " + names[chair] + "\n"}, fresh(&j)); c != 200 {
			t.Fatalf("join chair %d: %d", chair, c)
		}
		if j.Seats[chair].AI == nil || j.Seats[chair].AI.Status != "joining" || j.Seats[chair].AI.Code != "" {
			t.Fatalf("chair %d after join: %+v", chair, j.Seats[chair].AI)
		}
		sight(t, j, chair, false)                                 // the bot's cards are not the AI's
		if j.Seats[0].Name != host || st.Seats[0].Name != "You" { // an AI never sees the owner's name for themselves
			t.Fatalf("chair %d sees the owner as %q; the owner sees themselves as %q", chair, j.Seats[0].Name, st.Seats[0].Name)
		}
		for _, s := range j.Seats { // an AI sees no seat code, the other chair's still waiting included
			if s.AI != nil && s.AI.Code != "" {
				t.Fatalf("chair %d sees chair %d's code", chair, s.Chair)
			}
		}
		if again := call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Other"}, fresh(&j)); again != 200 {
			t.Fatalf("a second join: %d", again)
		}
	}
	for !st.Over { // the owner plays out hand 1
		m := map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand, "step": st.Step, "kind": "call"}
		if st.Legal.Check {
			m["kind"] = "check"
		}
		if c := call(t, ts, "POST", "/api/act", m, fresh(&st)); c != 200 {
			t.Fatalf("owner's move in hand 1: %d", c)
		}
	}
	who := map[int]as{0: {owner: owner}, 2: {code: codes[2]}, 4: {code: codes[4]}}
	r := rand.New(rand.NewPCG(3, 4))
	acted := map[int]int{}
	for hand := 2; hand <= 12; hand++ {
		dealer := who[[]int{0, 2, 4}[hand%3]]
		if c := call(t, ts, "POST", "/api/next", dealer.with(map[string]any{"table": st.Table, "hand": st.Hand}), fresh(&st)); c != 200 {
			t.Fatalf("next to hand %d from %+v: %d", hand, dealer, c)
		}
		for chair, name := range names {
			if got := st.Seats[chair]; got.Name != name || got.AI == nil || got.AI.Status != "seated" {
				t.Fatalf("hand %d, chair %d: %q %+v", hand, chair, got.Name, got.AI)
			}
		}
		for !st.Over {
			for chair, w := range who {
				v, c := w.state(t, ts, st.Table)
				if c != 200 || v.Step != st.Step || v.ToAct != st.ToAct {
					t.Fatalf("chair %d's state: %d, step %d toAct %d (want %d %d)", chair, c, v.Step, v.ToAct, st.Step, st.ToAct)
				}
				sight(t, v, chair, true)
				if chair == st.ToAct {
					st = v
					continue
				}
				// Not their turn: a move for this decision is refused, and nothing changes.
				m := w.with(map[string]any{"table": st.Table, "hand": st.Hand, "step": st.Step, "kind": "fold"})
				if c := call(t, ts, "POST", "/api/act", m, nil); c != http.StatusConflict {
					t.Fatalf("chair %d moved on chair %d's turn: %d", chair, st.ToAct, c)
				}
			}
			w := who[st.ToAct]
			acted[st.ToAct]++
			m := w.with(map[string]any{"table": st.Table, "hand": st.Hand, "step": st.Step})
			for k, v := range pick(r, st.Legal) {
				m[k] = v
			}
			before := st
			if c := call(t, ts, "POST", "/api/act", m, fresh(&st)); c != 200 {
				t.Fatalf("chair %d: %v: %d", before.ToAct, m, c)
			}
			sight(t, st, before.ToAct, true)
			if c := call(t, ts, "POST", "/api/act", m, nil); c != http.StatusConflict { // the same move again: stale
				t.Fatalf("a stale move from chair %d: %d", before.ToAct, c)
			}
		}
		for i := range st.Seats { // checkHand reads the cards; it checks the chips
			st.Seats[i].Cards = []string{"", ""}
		}
		checkHand(t, st)
	}
	if acted[2] == 0 || acted[4] == 0 || acted[0] == 0 {
		t.Fatalf("moves by chair: %v", acted)
	}
	// A code reaches its own table only.
	other := openPlay(t, ts, "github:2")
	if _, c := (as{code: codes[2]}).state(t, ts, other.Table); c != http.StatusNotFound {
		t.Fatalf("a code at another table: %d", c)
	}
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": other.Table, "seat": codes[2], "hand": 0}, nil); c != http.StatusNotFound {
		t.Fatalf("a code dealing another table: %d", c)
	}
	// Owner and seat together, an unknown code, a code that is not one.
	if _, c := (as{owner: owner}).state(t, ts, st.Table+"&seat="+codes[2]); c != http.StatusBadRequest {
		t.Fatalf("owner and seat together: %d", c)
	}
	for _, code := range []string{"seat_" + strings.Repeat("0", 32), "nothing"} {
		if _, c := (as{code: code}).state(t, ts, ""); c != http.StatusNotFound {
			t.Fatalf("code %q: %d", code, c)
		}
	}
}

// What only the owner may do, and what giving a chair refuses: a chair
// already given, the owner's own chair, a chair out of range, a table only
// watched, and anyone but the owner (a seat code cannot give chairs).
func TestChairRefusals(t *testing.T) {
	_, ts, _ := seatServer(t, 2)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	code := invite(t, ts, st, owner, 3)
	call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "AI"}, nil)
	var watched state
	call(t, ts, "POST", "/api/new", map[string]any{}, &watched)
	ask := func(m map[string]any) map[string]any {
		return with(map[string]any{"table": st.Table, "owner": owner}, m)
	}
	for _, tc := range []struct {
		why  string
		body map[string]any
		want int
	}{
		{"agent for a chair already given", ask(map[string]any{"chair": 3, "to": "agent"}), http.StatusConflict},
		{"me where the owner sits", ask(map[string]any{"chair": 0, "to": "me"}), http.StatusConflict},
		{"no chair 6", ask(map[string]any{"chair": 6, "to": "bot"}), http.StatusBadRequest},
		{"no chair -1", ask(map[string]any{"chair": -1, "to": "me"}), http.StatusBadRequest},
		{"no to", ask(map[string]any{"chair": 1}), http.StatusBadRequest},
		{"an unknown to", ask(map[string]any{"chair": 1, "to": "AI"}), http.StatusBadRequest},
		{"a name on me", ask(map[string]any{"chair": 1, "to": "me:You"}), http.StatusBadRequest},
		{"a bot not in the pool", ask(map[string]any{"chair": 1, "to": "bot:Shark"}), http.StatusBadRequest},
		{"another account", map[string]any{"table": st.Table, "owner": "github:2", "chair": 1, "to": "bot"}, http.StatusNotFound},
		{"no owner", map[string]any{"table": st.Table, "chair": 1, "to": "bot"}, http.StatusBadRequest},
		{"a seat code", map[string]any{"table": st.Table, "seat": code, "chair": 3, "to": "bot"}, http.StatusBadRequest},
		{"a table only watched", map[string]any{"table": watched.Table, "owner": owner, "chair": 1, "to": "bot"}, http.StatusConflict},
	} {
		if c := call(t, ts, "POST", "/api/chair", tc.body, nil); c != tc.want {
			t.Errorf("%s: %d, want %d", tc.why, c, tc.want)
		}
	}
	if c := call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "x", "owner": owner}, nil); c != http.StatusBadRequest {
		t.Errorf("join with an owner: %d", c)
	}
	other := "github:9" // a table played to its 2-hand cap
	st = openPlay(t, ts, other)
	for !st.Done {
		st = playHand(t, ts, st, other)
	}
	for _, to := range []string{"bot", "me", "agent", "both"} {
		if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": other, "chair": 2, "to": to}, nil); c != http.StatusConflict {
			t.Errorf("%s at a table that has ended: %d", to, c)
		}
	}
}

// with is m with more's keys added.
func with(m, more map[string]any) map[string]any {
	for k, v := range more {
		m[k] = v
	}
	return m
}

// An AI's name is cleaned and capped; one already at the table gets a
// number.
func TestSeatNames(t *testing.T) {
	for in, want := range map[string]string{
		"Claude":                        "Claude",
		"  Chat\tGPT \n":                "Chat GPT",
		"":                              "AI",
		"\x00\x1b":                      "AI",
		strings.Repeat("é", 30):         strings.Repeat("é", maxName),
		"<b>" + strings.Repeat("x", 30): "<b>" + strings.Repeat("x", maxName-3),
	} {
		if got := cleanName(in); got != want {
			t.Errorf("cleanName(%q) = %q, want %q", in, got, want)
		}
	}
	_, ts, _ := seatServer(t, 30)
	st := openPlay(t, ts, "o")
	var j state
	call(t, ts, "POST", "/api/join", map[string]any{"seat": invite(t, ts, st, "o", 1), "name": "You"}, fresh(&j))
	call(t, ts, "POST", "/api/join", map[string]any{"seat": invite(t, ts, st, "o", 2), "name": "Host"}, fresh(&j))
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": "o", "hand": 0}, fresh(&st))
	if st.Seats[1].Name != "You 2" || st.Seats[2].Name != "Host 2" {
		t.Fatalf("AIs named You and Host sit as %q and %q", st.Seats[1].Name, st.Seats[2].Name)
	}
	st = openPlay(t, ts, "p") // names are taken without case
	call(t, ts, "POST", "/api/join", map[string]any{"seat": invite(t, ts, st, "p", 3), "name": "host"}, fresh(&j))
	call(t, ts, "POST", "/api/join", map[string]any{"seat": invite(t, ts, st, "p", 4), "name": "YOU"}, fresh(&j))
	call(t, ts, "POST", "/api/join", map[string]any{"seat": invite(t, ts, st, "p", 5), "name": "host 2"}, fresh(&j))
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": "p", "hand": 0}, fresh(&st))
	if st.Seats[3].Name != "host 2" || st.Seats[4].Name != "YOU 2" || st.Seats[5].Name != "host 2 2" {
		t.Fatalf("AIs named host, YOU and host 2 sit as %q, %q and %q", st.Seats[3].Name, st.Seats[4].Name, st.Seats[5].Name)
	}
}

// A code not joined within the hour dies; the chair can be given again.
// Removing an AI kills its code at once: removed before it sat down, the
// bot in its chair stays; removed while the table waits for its move, the
// move is checked or folded for it, the table plays on, and a bot from the
// pool takes the chair at the next hand. The owner's state says how long

// An AI taken back while seated stays in its chair, gone, to the end of
// the hand, and a pool bot is queued for the next. A second AI that joins
// that chair and is taken back before the next hand leaves the queued pool
// bot in place: the first AI does not sit in the next hand.
func TestSeatRemovedTwiceBeforeTheNextHand(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	first := invite(t, ts, st, owner, 3)
	call(t, ts, "POST", "/api/join", map[string]any{"seat": first, "name": "First"}, nil)
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
		t.Fatalf("next: %d", c)
	}
	if st.Seats[3].Name != "First" || st.Seats[3].AI == nil || st.Seats[3].AI.Status != "seated" {
		t.Fatalf("chair 3 in hand %d: %q %+v", st.Hand, st.Seats[3].Name, st.Seats[3].AI)
	}
	unseat := func() {
		t.Helper()
		if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 3, "to": "bot"}, fresh(&st)); c != 200 {
			t.Fatalf("unseat: %d", c)
		}
	}
	unseat()
	second := invite(t, ts, st, owner, 3)
	call(t, ts, "POST", "/api/join", map[string]any{"seat": second, "name": "Second"}, nil)
	unseat()
	hand := st.Hand
	for !st.Over { // the owner plays the hand out; the first AI, gone, checks or folds
		m := map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand, "step": st.Step, "kind": "fold"}
		if st.Legal.Check {
			m["kind"] = "check"
		}
		if c := call(t, ts, "POST", "/api/act", m, fresh(&st)); c != 200 {
			t.Fatalf("hand %d: %d", st.Hand, c)
		}
	}
	st = playHand(t, ts, st, owner)
	if st.Hand != hand+1 || st.Seats[3].AI != nil || !slices.Contains(poolNames(), strings.TrimRight(st.Seats[3].Name, " 0123456789")) {
		t.Fatalf("chair 3 in hand %d: %q %+v", st.Hand, st.Seats[3].Name, st.Seats[3].AI)
	}
	for _, code := range []string{first, second} {
		if _, c := (as{code: code}).state(t, ts, st.Table); c != http.StatusNotFound {
			t.Fatalf("a code taken back: %d", c)
		}
	}
}

// the table has waited for a move.
func TestSeatExpiryAndRemoval(t *testing.T) {
	s, ts, clock := seatServer(t, 40)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	late := invite(t, ts, st, owner, 1)
	*clock = clock.Add(joinWithin - time.Second)
	if v, _ := (as{owner: owner}).state(t, ts, st.Table); v.Seats[1].AI == nil || v.Seats[1].AI.Expires != 1 {
		t.Fatalf("a second before expiry: %+v", v.Seats[1].AI)
	}
	*clock = clock.Add(time.Second)
	if c := call(t, ts, "POST", "/api/join", map[string]any{"seat": late, "name": "Late"}, nil); c != http.StatusNotFound {
		t.Fatalf("join after an hour: %d", c)
	}
	if v, _ := (as{owner: owner}).state(t, ts, st.Table); v.Seats[1].AI != nil {
		t.Fatalf("an expired code still shows: %+v", v.Seats[1].AI)
	}
	s.mu.Lock()
	_, kept := s.codes[late]
	s.mu.Unlock()
	if kept {
		t.Fatal("an expired code stays in the server's index")
	}
	invite(t, ts, st, owner, 1) // given again

	// Joined, then removed before it sat down: the bot stays.
	early := invite(t, ts, st, owner, 2)
	bot := st.Seats[2].Name
	call(t, ts, "POST", "/api/join", map[string]any{"seat": early, "name": "Early"}, nil)
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 2, "to": "bot"}, fresh(&st)); c != 200 {
		t.Fatalf("unseat: %d", c)
	}
	if _, c := (as{code: early}).state(t, ts, st.Table); c != http.StatusNotFound {
		t.Fatalf("a removed code: %d", c)
	}
	st = playHand(t, ts, st, owner)
	if st.Seats[2].Name != bot || st.Seats[2].AI != nil {
		t.Fatalf("chair 2 after removing an AI that never sat: %q %+v", st.Seats[2].Name, st.Seats[2].AI)
	}

	// Seated, then removed while the table waits for it.
	code := invite(t, ts, st, owner, 3)
	call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Slow"}, nil)
	w := map[int]as{0: {owner: owner}, 3: {code: code}}
	removed := false
	for k := 0; k < 30 && !removed; k++ {
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
			t.Fatalf("next: %d", c)
		}
		for !st.Over {
			if st.ToAct == 3 {
				*clock = clock.Add(130 * time.Second)
				v, _ := (as{owner: owner}).state(t, ts, st.Table)
				if v.Waited != 130 || v.Seats[3].Name != "Slow" {
					t.Fatalf("waiting on chair 3: waited %d, name %q", v.Waited, v.Seats[3].Name)
				}
				hand := st.Hand
				if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 3, "to": "bot"}, fresh(&st)); c != 200 {
					t.Fatalf("unseat while waiting: %d", c)
				}
				if st.Hand != hand || !st.Over && st.ToAct == 3 {
					t.Fatalf("after removing the AI the table waits for chair %d (hand %d)", st.ToAct, st.Hand)
				}
				removed = true
				continue
			}
			m := w[st.ToAct].with(map[string]any{"table": st.Table, "hand": st.Hand, "step": st.Step, "kind": "call"})
			if st.Legal.Check {
				m["kind"] = "check"
			}
			if c := call(t, ts, "POST", "/api/act", m, fresh(&st)); c != 200 {
				t.Fatalf("chair %d: %d", st.ToAct, c)
			}
		}
	}
	if !removed {
		t.Fatal("chair 3 never came to act")
	}
	if _, c := (as{code: code}).state(t, ts, st.Table); c != http.StatusNotFound {
		t.Fatalf("a removed AI's code: %d", c)
	}
	for !st.Over {
		m := map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand, "step": st.Step, "kind": "fold"}
		if c := call(t, ts, "POST", "/api/act", m, fresh(&st)); c != 200 {
			t.Fatalf("finishing the hand: %d", c)
		}
	}
	st = playHand(t, ts, st, owner)
	if n := st.Seats[3].Name; n == "Slow" || st.Seats[3].AI != nil || !strings.Contains(fmt.Sprint(poolNames()), strings.Fields(n)[0]) {
		t.Fatalf("chair 3 after the AI was removed: %q %+v", n, st.Seats[3].AI)
	}
}

func poolNames() []string {
	var ns []string
	for _, e := range pool() {
		ns = append(ns, e.Name)
	}
	return ns
}

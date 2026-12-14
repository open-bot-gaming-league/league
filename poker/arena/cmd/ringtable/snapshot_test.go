package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"net/http"
	"net/http/httptest"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// snapServer is a seat server with -snapshots: a clock the test moves,
// seeds from a fixed stream.
func snapServer(t *testing.T, hands int) (*server, *httptest.Server) {
	s, ts, _ := seatServer(t, hands)
	s.snapshots = true
	return s, ts
}

// noSnap is st without its snapshot, for comparing two servers' answers.
func noSnap(st state) state { st.Snapshot = nil; return st }

// follow checks that an answer carries the snapshot after last, and
// returns it.
func follow(t *testing.T, st state, last *snapshot) *snapshot {
	t.Helper()
	sn := st.Snapshot
	if sn == nil {
		t.Fatalf("hand %d: an answer that changed the table has no snapshot", st.Hand)
	}
	want := int64(0)
	if last != nil {
		want = last.Seq
	}
	if sn.From != want || sn.Seq != want+1 {
		t.Fatalf("hand %d: snapshot %d from %d after %d", st.Hand, sn.Seq, sn.From, want)
	}
	return sn
}

// restore restores sn on ts and returns the owner's state.
func restore(t *testing.T, ts *httptest.Server, sn *snapshot) state {
	t.Helper()
	b, _ := json.Marshal(sn) // as the caller kept it
	var back snapshot
	json.Unmarshal(b, &back)
	var st state
	if c := call(t, ts, "POST", "/api/restore", map[string]any{"snapshot": back}, &st); c != 200 {
		t.Fatalf("restore: %d", c)
	}
	if st.Snapshot != nil {
		t.Fatal("restore answered a snapshot")
	}
	return st
}

// A play table saved as it waits for the owner's move, with seat changes
// queued and an AI invited and another joined, comes back on another
// server as it was: the same state for the owner and the AI, its seat
// codes good, and from there both play alike, each answer's snapshot the
// next after the one before.
func TestRestoreMidHand(t *testing.T) {
	_, a := snapServer(t, 200)
	_, b := snapServer(t, 200)
	owner := "github:1"
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st)
	last := follow(t, st, nil)
	for st.Over || st.Hand < 3 {
		if !st.Over { // the owner's move, any
			m := pick(rand.New(rand.NewPCG(uint64(st.Hand), uint64(st.Step))), st.Legal)
			m["table"], m["owner"], m["hand"], m["step"] = st.Table, owner, st.Hand, st.Step
			call(t, a, "POST", "/api/act", m, fresh(&st))
		} else {
			call(t, a, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
		}
		last = follow(t, st, last)
	}
	for _, ch := range []struct {
		chair int
		to    string
	}{{5, "bot:Caller"}, {3, "agent"}, {4, "agent"}} {
		if c := call(t, a, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": ch.chair, "to": ch.to}, fresh(&st)); c != 200 {
			t.Fatalf("chair %d to %s: %d", ch.chair, ch.to, c)
		}
		last = follow(t, st, last)
	}
	invited, joining := st.Seats[3].AI.Code, st.Seats[4].AI.Code
	var j state
	if c := call(t, a, "POST", "/api/join", map[string]any{"seat": joining, "name": "Claude"}, &j); c != 200 {
		t.Fatalf("join: %d", c)
	}
	last = follow(t, j, last)
	call(t, a, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, fresh(&st))
	if st.Over || st.Snapshot != nil {
		t.Fatalf("the table to save: over %v; a state read answered a snapshot", st.Over)
	}
	got := restore(t, b, last)
	var back state
	call(t, b, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, &back)
	if !reflect.DeepEqual(back.Log, st.Log) {
		t.Fatalf("the restored log:\n%+v\nwas:\n%+v", back.Log, st.Log)
	}
	st.Log = nil
	if !reflect.DeepEqual(noSnap(got), st) {
		t.Fatalf("restored:\n%+v\nwas:\n%+v", got, st)
	}
	var ja, jb state
	call(t, a, "GET", "/api/state?seat="+joining, nil, &ja)
	call(t, b, "GET", "/api/state?seat="+joining, nil, &jb)
	if !reflect.DeepEqual(ja, jb) || ja.Seats[4].AI == nil || ja.Seats[4].AI.Status != "joining" {
		t.Fatalf("the AI's state:\n%+v\n%+v", jb, ja)
	}
	var ia, ib state // the invited code still joins, on either
	if ca, cb := call(t, a, "POST", "/api/join", map[string]any{"seat": invited, "name": "Bot"}, &ia),
		call(t, b, "POST", "/api/join", map[string]any{"seat": invited, "name": "Bot"}, &ib); ca != 200 || cb != 200 || !reflect.DeepEqual(noSnap(ia), noSnap(ib)) {
		t.Fatalf("the invited code joins: %d and %d", ca, cb)
	}
	lastB := ib.Snapshot
	if lastB == nil || lastB.From != last.Seq {
		t.Fatalf("the restored table's first snapshot: %+v, after %d", lastB, last.Seq)
	}
	// Random bots for chair 1, drawn alike: the draws so far came back too.
	for i := range 8 {
		var da, db state
		ca := call(t, a, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 1, "to": "bot"}, &da)
		cb := call(t, b, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 1, "to": "bot"}, &db)
		if ca != 200 || cb != 200 || !reflect.DeepEqual(da.Snapshot.Players, db.Snapshot.Players) || !reflect.DeepEqual(da.Snapshot.Next, db.Snapshot.Next) {
			t.Fatalf("random bot %d for chair 1: %d and %d", i, ca, cb)
		}
		lastB = follow(t, db, lastB)
	}
	// Play on at both, the same moves: the owner's, and the AIs' when it is
	// theirs (chair 3's seat code, chair 4's).
	codes := map[int]string{3: invited, 4: joining}
	step := func(ts *httptest.Server, s state) (state, int) {
		var out state
		m := map[string]any{"table": s.Table, "hand": s.Hand}
		path := "/api/next"
		if !s.Over {
			path = "/api/act"
			mv := pick(rand.New(rand.NewPCG(uint64(s.Hand), uint64(s.Step))), s.Legal)
			for k, v := range mv {
				m[k] = v
			}
			m["step"] = s.Step
		}
		if code, ok := codes[s.ToAct]; ok && !s.Over {
			delete(m, "table")
			m["seat"] = code
		} else {
			m["owner"] = owner
		}
		c := call(t, ts, "POST", path, m, &out)
		return out, c
	}
	view := func(ts *httptest.Server, s state) state { // as the one to act sees it, or the owner
		var out state
		if code, ok := codes[s.ToAct]; ok && !s.Over {
			call(t, ts, "GET", "/api/state?seat="+code, nil, &out)
		} else {
			call(t, ts, "GET", "/api/state?table="+s.Table+"&owner="+owner, nil, &out)
		}
		return out
	}
	sa, sb := view(a, st), view(b, st)
	for moves := 0; sa.Hand < st.Hand+15; moves++ {
		na, ca := step(a, sa)
		nb, cb := step(b, sb)
		if ca != 200 || cb != 200 || !reflect.DeepEqual(noSnap(na), noSnap(nb)) {
			t.Fatalf("move %d after the restore (hand %d): %d and %d\n%+v\n%+v", moves, sa.Hand, ca, cb, noSnap(nb), noSnap(na))
		}
		lastB = follow(t, nb, lastB)
		sa, sb = view(a, na), view(b, nb)
	}
}

// A watched table comes back on another server, and plays the hands it
// would have.
func TestRestoreWatchTable(t *testing.T) {
	_, a := snapServer(t, 100)
	_, b := snapServer(t, 100)
	st := open(t, a, 77)
	last := follow(t, st, nil)
	for range 5 {
		call(t, a, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, fresh(&st))
		last = follow(t, st, last)
	}
	// Between hands a restored table has no last hand to show: its seats
	// and their numbers, the same.
	numbers := func(s state) []string {
		var out []string
		for _, x := range s.Seats {
			out = append(out, fmt.Sprintf("%s stack %d hands %d net %d rebuys %d off %d", x.Name, x.Stack, x.Hands, x.Net, x.Rebuys, x.Off))
		}
		return append(out, fmt.Sprintf("table %s hand %d over %v done %v", s.Table, s.Hand, s.Over, s.Done))
	}
	if got := restore(t, b, last); !reflect.DeepEqual(numbers(got), numbers(st)) {
		t.Fatalf("restored:\n%v\nwas:\n%v", numbers(got), numbers(st))
	}
	sb := st
	for range 10 {
		call(t, a, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, fresh(&st))
		call(t, b, "POST", "/api/next", map[string]any{"table": sb.Table, "hand": sb.Hand}, fresh(&sb))
		if !reflect.DeepEqual(noSnap(st), noSnap(sb)) {
			t.Fatalf("hand %d differs after the restore", st.Hand)
		}
	}
}

// Without -snapshots no answer carries one and there is no api/restore;
// with it, a state read carries none, a table still open here is not
// restored over, and a snapshot that names what the server does not have,
// or whose parts don't fit, is refused.
func TestRestoreRefuses(t *testing.T) {
	_, plain, _ := seatServer(t, 40)
	owner := "github:1"
	raw := func(ts *httptest.Server, path string, in any) (int, string) {
		b, _ := json.Marshal(in)
		res, err := http.Post(ts.URL+path, "application/json", bytes.NewReader(b))
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		var out bytes.Buffer
		out.ReadFrom(res.Body)
		return res.StatusCode, out.String()
	}
	if c, body := raw(plain, "/api/new", map[string]any{"play": true, "owner": owner}); c != 200 || strings.Contains(body, "snapshot") || strings.Contains(body, "seed") {
		t.Fatalf("a play table on a server without -snapshots: %d %s", c, body)
	}
	if c, _ := raw(plain, "/api/restore", map[string]any{"snapshot": map[string]any{}}); c == 200 {
		t.Fatal("api/restore on a server without -snapshots")
	}

	_, a := snapServer(t, 40)
	_, b := snapServer(t, 40)
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st)
	good := st.Snapshot
	if c := call(t, a, "POST", "/api/restore", map[string]any{"snapshot": good}, nil); c != http.StatusConflict {
		t.Fatalf("restoring a table still open here: %d", c)
	}
	copyOf := func() *snapshot {
		bs, _ := json.Marshal(good)
		var sn snapshot
		json.Unmarshal(bs, &sn)
		return &sn
	}
	for name, bad := range map[string]func(*snapshot){
		"a bot not in the pool":              func(sn *snapshot) { sn.Players[sn.Chairs[1]].Bot = "Shark" },
		"five chairs":                        func(sn *snapshot) { sn.Chairs = sn.Chairs[:5] },
		"a player in two chairs":             func(sn *snapshot) { sn.Chairs[2] = sn.Chairs[1] },
		"a bad table id":                     func(sn *snapshot) { sn.Table = "../x" },
		"the owner's seat a bot":             func(sn *snapshot) { sn.Me = sn.Chairs[1] },
		"a name never taken":                 func(sn *snapshot) { sn.Players[sn.Chairs[1]].Name = "Nobody" },
		"a watched table's owner":            func(sn *snapshot) { sn.Owned = false },
		"a bad seat code":                    func(sn *snapshot) { sn.AIs = []aiSnapshot{{Chair: 2, Code: "seat_x", Seat: -1}} },
		"the session's chairs":               func(sn *snapshot) { sn.Session.Chairs = sn.Session.Chairs[:5] },
		"the owner's chair not their seat's": func(sn *snapshot) { sn.You = 3 },
		"stood up, their seat in another chair": func(sn *snapshot) {
			sn.Chairs[0], sn.Chairs[2] = sn.Chairs[2], sn.Chairs[0]
			sn.Stood, sn.Players[sn.Me].Gone = true, true
		},
		"stood up, not gone": func(sn *snapshot) { sn.Stood = true },
		"an AI in another chair as the owner's seat": func(sn *snapshot) {
			sn.AIs = []aiSnapshot{{Chair: 2, Code: "seat_" + strings.Repeat("ab", 16), Seat: sn.Me, Joined: true}}
		},
		"an AI whose seat is in no chair": func(sn *snapshot) {
			sn.Players = append(sn.Players, seatedPlayer{Name: "Claude"})
			sn.Names = append(sn.Names, "claude")
			sn.AIs = []aiSnapshot{{Chair: 2, Code: "seat_" + strings.Repeat("ab", 16), Seat: len(sn.Players) - 1, Joined: true}}
		},
		"a person who is no one's seat": func(sn *snapshot) {
			sn.Players = append(sn.Players, seatedPlayer{Name: "Claude"})
			sn.Names = append(sn.Names, "claude")
			sn.Chairs[3] = len(sn.Players) - 1
		},
		"an unknown key": nil,
	} {
		in := map[string]any{"snapshot": copyOf()}
		if bad != nil {
			bad(in["snapshot"].(*snapshot))
		} else {
			bs, _ := json.Marshal(copyOf())
			var m map[string]any
			json.Unmarshal(bs, &m)
			m["extra"] = 1
			in["snapshot"] = m
		}
		_, fresh := snapServer(t, 40) // each on its own server: one wrongly opened can't make the rest 409
		if c, body := raw(fresh, "/api/restore", in); c != http.StatusBadRequest {
			t.Errorf("%s: %d %s", name, c, body)
		}
	}
	named := copyOf() // and the good one, after all that, with a bot's name as a table that had many gives it
	named.Players[named.Chairs[1]].Name = "Caller 7"
	named.Names = append(named.Names, "caller 7")
	if got := restore(t, b, named); got.Table != st.Table || got.Seats[1].Name != "Caller 7" {
		t.Fatalf("restored table %q, chair 1 %q", got.Table, got.Seats[1].Name)
	}
	var again state
	if c := call(t, b, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, &again); c != 200 || again.Snapshot != nil {
		t.Fatalf("a state read of the restored table: %d, snapshot %v", c, again.Snapshot != nil)
	}
}

// The owner stands up from their chair while the table waits for their
// agent's move in another: saved there, the table comes back with the
// owner gone from the hand, and plays their chair for them, as the table
// it was would.
func TestRestoreOwnerWhoStoodUp(t *testing.T) {
	_, a := snapServer(t, 200)
	_, b := snapServer(t, 200)
	owner := "github:1"
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st)
	code := invite(t, a, st, owner, 4)
	call(t, a, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, nil)
	stay := func(l *legal) map[string]any { // check or call: stay in the hand
		if l.Check {
			return map[string]any{"kind": "check"}
		}
		return map[string]any{"kind": "call"}
	}
	var last state
	for hands := 0; ; {
		var cur state
		call(t, a, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, &cur)
		switch {
		case cur.Over:
			if hands++; hands > 100 {
				t.Fatal("no hand waited for the agent with the owner still in it")
			}
			call(t, a, "POST", "/api/next", map[string]any{"table": cur.Table, "owner": owner, "hand": cur.Hand}, nil)
			continue
		case cur.ToAct == 0:
			m := stay(cur.Legal)
			m["table"], m["owner"], m["hand"], m["step"] = cur.Table, owner, cur.Hand, cur.Step
			call(t, a, "POST", "/api/act", m, nil)
			continue
		case cur.ToAct == 4 && !cur.Seats[0].Folded && cur.Round < 3:
			call(t, a, "POST", "/api/chair", map[string]any{"table": cur.Table, "owner": owner, "chair": 0, "to": "bot"}, &last)
		}
		if last.Snapshot != nil {
			break
		}
		var j state
		call(t, a, "GET", "/api/state?seat="+code, nil, &j)
		m := stay(j.Legal)
		m["seat"], m["hand"], m["step"] = code, j.Hand, j.Step
		call(t, a, "POST", "/api/act", m, nil)
	}
	if !last.Stood || last.Over || last.ToAct != 4 {
		t.Fatalf("after standing up: stood %v, over %v, to act %d", last.Stood, last.Over, last.ToAct)
	}
	got := restore(t, b, last.Snapshot)
	if !reflect.DeepEqual(noSnap(got), noSnap(last)) {
		t.Fatalf("restored:\n%+v\nwas:\n%+v", got, last)
	}
	for range 30 { // the agent's moves, the same at both; the owner's chair is played for them
		var ja, jb state
		call(t, a, "GET", "/api/state?seat="+code, nil, &ja)
		call(t, b, "GET", "/api/state?seat="+code, nil, &jb)
		if !reflect.DeepEqual(ja, jb) {
			t.Fatalf("the agent's state differs at hand %d step %d", ja.Hand, ja.Step)
		}
		if ja.Done {
			break
		}
		m := map[string]any{"seat": code, "hand": ja.Hand}
		path := "/api/next"
		if !ja.Over {
			path = "/api/act"
			if ja.ToAct != 4 {
				t.Fatalf("hand %d waits for chair %d, not the agent's", ja.Hand, ja.ToAct)
			}
			for k, v := range stay(ja.Legal) {
				m[k] = v
			}
			m["step"] = ja.Step
		}
		if ca, cb := call(t, a, "POST", path, m, nil), call(t, b, "POST", path, m, nil); ca != 200 || cb != 200 {
			t.Fatalf("%s at hand %d: %d and %d", path, ja.Hand, ca, cb)
		}
	}
}

// Two restores of one snapshot at once: one opens the table, the other is
// refused (409), even while the first is still loading its bots, for a
// table with seat codes and for one only watched; and the table's seat
// codes find it as soon as the restore answers.
func TestRestoreTwiceAtOnce(t *testing.T) {
	_, a := snapServer(t, 100)
	owner := "github:1"
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st)
	code := invite(t, a, st, owner, 3)
	var j state
	call(t, a, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, &j)
	watched := open(t, a, 5)
	for _, sn := range []*snapshot{j.Snapshot, watched.Snapshot} {
		gate, entered := make(chan struct{}), make(chan struct{}, 64)
		s, _, _ := seatServer(t, 100)
		s.snapshots = true
		for i := range s.pool { // a load that waits at the gate: the window two restores could share
			seat := s.pool[i].Seat
			s.pool[i].Seat = func() (sdk.Bot, error) { entered <- struct{}{}; <-gate; return seat() }
		}
		b := serve(t, s)
		codes := make(chan int, 2)
		go func() { codes <- call(t, b, "POST", "/api/restore", map[string]any{"snapshot": sn}, nil) }()
		select {
		case <-entered: // the first is loading
		case <-time.After(10 * time.Second):
			t.Fatal("the first restore never loaded a bot")
		}
		go func() { codes <- call(t, b, "POST", "/api/restore", map[string]any{"snapshot": sn}, nil) }()
		var first int
		select {
		case first = <-codes: // the second, refused at once
		case <-entered: // the second is loading too: both would open the table
			close(gate)
			t.Fatalf("a second restore of table %s loads bots while the first does: %d %d", sn.Table, <-codes, <-codes)
		case <-time.After(10 * time.Second):
			t.Fatal("the second restore neither answered nor loaded")
		}
		close(gate)
		var second int
		select {
		case second = <-codes:
		case <-time.After(10 * time.Second):
			t.Fatal("the first restore never answered")
		}
		if first != http.StatusConflict || second != 200 {
			t.Fatalf("table %s: the second restore %d, the first %d", sn.Table, first, second)
		}
		if c := call(t, b, "POST", "/api/restore", map[string]any{"snapshot": sn}, nil); c != http.StatusConflict {
			t.Fatalf("a restore of table %s once open: %d", sn.Table, c)
		}
	}
	_, b := snapServer(t, 100)
	var seen state
	broken := *j.Snapshot // a restore that fails gives back the seat codes it claimed
	broken.Session.Chairs = broken.Session.Chairs[:5]
	if c := call(t, b, "POST", "/api/restore", map[string]any{"snapshot": broken}, nil); c != http.StatusBadRequest {
		t.Fatalf("a broken restore: %d", c)
	}
	restore(t, b, j.Snapshot)
	if c := call(t, b, "GET", "/api/state?seat="+code, nil, &seen); c != 200 || seen.Seats[3].AI == nil {
		t.Fatalf("the joined seat code after the restore: %d", c)
	}
}

// An agent shares the owner's chair; mid-hand the owner moves to another
// chair (their old seat plays on to the end of the hand, and the agent's
// code dies), then stands up from that one. Saved at each of these, the
// table comes back on another server and plays on alike.
func TestRestoreOwnerMovesAndShares(t *testing.T) {
	_, a := snapServer(t, 200)
	owner := "github:1"
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st)
	code := invite(t, a, st, owner, 0) // shared with the owner
	var j state
	call(t, a, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, &j)
	snaps := []*snapshot{j.Snapshot}
	for st.Over || st.ToAct != 0 { // to a decision of the owner's in chair 0, the agent acting there
		if st.Over {
			call(t, a, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
			snaps = append(snaps, st.Snapshot)
			continue
		}
		t.Fatalf("hand %d waits for chair %d", st.Hand, st.ToAct)
	}
	m := map[string]any{"seat": code, "hand": st.Hand, "step": st.Step, "kind": "call"}
	if st.Legal.Check {
		m["kind"] = "check"
	}
	if c := call(t, a, "POST", "/api/act", m, fresh(&j)); c != 200 {
		t.Fatalf("the agent's move in the shared chair: %d", c)
	}
	snaps = append(snaps, j.Snapshot)
	call(t, a, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, fresh(&st))
	for _, to := range []struct {
		chair int
		to    string
	}{{2, "me"}, {2, "bot"}} {
		if c := call(t, a, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": to.chair, "to": to.to}, fresh(&st)); c != 200 {
			t.Fatalf("chair %d to %s: %d", to.chair, to.to, c)
		}
		snaps = append(snaps, st.Snapshot)
	}
	moved := snaps[len(snaps)-2] // the owner moved mid-hand: their old seat plays on in chair 0, gone
	if old := moved.Players[moved.Chairs[0]]; !old.Owner || !old.Gone || moved.Chairs[0] == moved.Me || moved.You != 2 {
		t.Fatalf("after the owner moved to chair 2 mid-hand: chair 0 holds %+v, me %d, you %d", old, moved.Me, moved.You)
	}
	for i, sn := range snaps {
		if sn == nil {
			t.Fatalf("snapshot %d missing", i)
		}
		_, b := snapServer(t, 200)
		got := restore(t, b, sn)
		var was state
		_, c := snapServer(t, 200)
		was = restore(t, c, sn) // two restores of one snapshot play alike, and like the table did
		if !reflect.DeepEqual(got, was) {
			t.Fatalf("snapshot %d: two restores differ", i)
		}
		for range 6 {
			if got.Done {
				break
			}
			m := map[string]any{"table": got.Table, "owner": owner, "hand": got.Hand}
			path := "/api/next"
			if !got.Over {
				if got.Legal == nil {
					t.Fatalf("snapshot %d: hand %d waits for chair %d, which the owner can't move", i, got.Hand, got.ToAct)
				}
				path = "/api/act"
				m["step"], m["kind"] = got.Step, "call"
				if got.Legal.Check {
					m["kind"] = "check"
				}
			}
			var nb, nc state
			cb, cc := call(t, b, "POST", path, m, &nb), call(t, c, "POST", path, m, &nc)
			if cb != 200 || cc != 200 || !reflect.DeepEqual(noSnap(nb), noSnap(nc)) {
				t.Fatalf("snapshot %d: %s at hand %d: %d and %d", i, path, got.Hand, cb, cc)
			}
			got = noSnap(nb)
		}
	}
}

// Each copy of a table has its own name in its snapshots, and the seq it
// began at: a new table's begins at 0, one restored at the snapshot's
// seq. api/drop lets go of a server's copy: the owner's, named, and only
// the copy named; a table the server doesn't have, or not for that owner,
// or another copy of it, is no error and is left alone.
func TestCopiesAndDrop(t *testing.T) {
	_, a := snapServer(t, 200)
	_, b := snapServer(t, 200)
	owner := "github:1"
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st)
	first := follow(t, st, nil)
	if len(first.Copy) != 16 || first.Base != 0 {
		t.Fatalf("a new table's copy %q from %d", first.Copy, first.Base)
	}
	call(t, a, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 5, "to": "bot"}, fresh(&st))
	last := follow(t, st, first)
	if last.Copy != first.Copy || last.Base != 0 {
		t.Fatalf("the same copy's next snapshot: %q from %d", last.Copy, last.Base)
	}
	restore(t, b, last)
	var sb state
	call(t, b, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 4, "to": "bot"}, &sb)
	nb := follow(t, sb, last)
	if nb.Copy == last.Copy || len(nb.Copy) != 16 || nb.Base != last.Seq {
		t.Fatalf("the restored copy's first snapshot: %q from %d, after %q at %d", nb.Copy, nb.Base, last.Copy, last.Seq)
	}
	drop := func(ts *httptest.Server, body map[string]any) (int, bool) {
		var out struct {
			Dropped bool `json:"dropped"`
		}
		c := call(t, ts, "POST", "/api/drop", body, &out)
		return c, out.Dropped
	}
	if c, d := drop(b, map[string]any{"table": st.Table, "copy": nb.Copy, "owner": "github:2"}); c != 200 || d {
		t.Fatalf("another owner's drop: %d %v", c, d)
	}
	if c := call(t, b, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, &sb); c != 200 {
		t.Fatalf("after another owner's drop, the table: %d", c)
	}
	if c, d := drop(b, map[string]any{"table": st.Table, "copy": last.Copy, "owner": owner}); c != 200 || d {
		t.Fatalf("a drop naming the other copy: %d %v", c, d)
	}
	if c := call(t, b, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, &sb); c != 200 {
		t.Fatalf("after a drop naming the other copy, the table: %d", c)
	}
	if c, d := drop(a, map[string]any{"table": st.Table, "copy": first.Copy, "owner": owner}); c != 200 || !d {
		t.Fatalf("the owner's drop: %d %v", c, d)
	}
	if c := call(t, a, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, &st); c != 404 {
		t.Fatalf("a dropped table: %d", c)
	}
	if c, d := drop(a, map[string]any{"table": st.Table, "copy": first.Copy, "owner": owner}); c != 200 || d {
		t.Fatalf("a second drop: %d %v", c, d)
	}
	if c := call(t, a, "POST", "/api/drop", map[string]any{"copy": first.Copy, "owner": owner}, nil); c != 400 {
		t.Fatalf("a drop naming no table: %d", c)
	}
	if c := call(t, a, "POST", "/api/drop", map[string]any{"table": st.Table, "owner": owner}, nil); c != 400 {
		t.Fatalf("a drop naming no copy: %d", c)
	}
	restore(t, a, nb) // a dropped table comes back from its snapshot
	if c := call(t, a, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, &st); c != 200 {
		t.Fatalf("restored after the drop: %d", c)
	}
	_, plain, _ := seatServer(t, 200)
	if c := call(t, plain, "POST", "/api/drop", map[string]any{"table": st.Table, "copy": first.Copy, "owner": owner}, nil); c != 404 {
		t.Fatalf("a drop at a server without -snapshots: %d", c)
	}
}

// A table's names stay within maxNames however many times its chairs
// change hands, and a restore from its last snapshot still opens: names
// no one holds are let go (a table changed 80 times keeps only the names
// in use).
func TestNamesStayWithinWhatATableSeats(t *testing.T) {
	_, a := snapServer(t, 200)
	_, b := snapServer(t, 200)
	owner := "github:1"
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": owner}, &st)
	sn := follow(t, st, nil)
	for i := range 80 {
		if c := call(t, a, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 1 + i%5, "to": "bot"}, fresh(&st)); c != 200 {
			t.Fatalf("change %d: %d", i, c)
		}
		sn = follow(t, st, sn)
		if len(sn.Names) > maxNames {
			t.Fatalf("after %d changes the snapshot keeps %d names, past %d: %v", i+1, len(sn.Names), maxNames, sn.Names)
		}
	}
	restore(t, b, sn)
	var sb state
	if c := call(t, b, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 2, "to": "bot"}, &sb); c != 200 {
		t.Fatalf("a change after the restore: %d", c)
	}
}

// A restore may be bigger than another request: a snapshot and its
// versions' signed URLs.
func TestRestoreTakesItsURLs(t *testing.T) {
	_, a := snapServer(t, 200)
	_, b := snapServer(t, 200)
	var st state
	call(t, a, "POST", "/api/new", map[string]any{"play": true, "owner": "github:1"}, &st)
	url := "https://storage.example/" + strings.Repeat("x", 1000)
	data := map[string]string{}
	for i := range 200 {
		data[fmt.Sprintf("f%d.bin", i)] = url
	}
	v := map[string]any{"name": "Not seated", "module": strings.Repeat("a", 64), "data": strings.Repeat("b", 64), "peak": 1 << 20,
		"files": map[string]any{"module": url, "data": data}}
	raw, _ := json.Marshal(map[string]any{"snapshot": st.Snapshot, "versions": []any{v}})
	res, err := http.Post(b.URL+"/api/restore", "application/json", bytes.NewReader(raw))
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	var out struct {
		Error string `json:"error"`
	}
	json.NewDecoder(res.Body).Decode(&out)
	if len(raw) < 1<<17 || res.StatusCode != 400 || !strings.Contains(out.Error, "does not seat it") {
		t.Fatalf("a %d-byte restore: %d %q", len(raw), res.StatusCode, out.Error)
	}
}

// api/give hands a table to another owner where it is, as it is: the
// next hand goes on from it as theirs, its snapshot names them, a table
// they had there is let go, and the owner it was given by has none.
func TestGive(t *testing.T) {
	_, ts := snapServer(t, 200)
	visitor, account := "visitor:1", "github:1"
	st := openPlay(t, ts, visitor)
	call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": visitor, "chair": 0, "to": "bot"}, fresh(&st))
	for st.Hand < 3 {
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": visitor, "hand": st.Hand}, fresh(&st)); c != 200 {
			t.Fatalf("next: %d", c)
		}
	}
	had := openPlay(t, ts, account)
	give := func(body map[string]any) (int, state) {
		var out state
		return call(t, ts, "POST", "/api/give", body, &out), out
	}
	for _, bad := range []map[string]any{{"owner": visitor}, {"to": account}, {"owner": visitor, "to": visitor}} {
		if c, _ := give(bad); c != 400 {
			t.Fatalf("give %v: %d", bad, c)
		}
	}
	if c, _ := give(map[string]any{"owner": "visitor:2", "to": account}); c != 404 {
		t.Fatalf("a give by an owner with no table: %d", c)
	}
	if c, _ := give(map[string]any{"owner": visitor, "to": account}); c != 409 { // the account has a table here
		t.Fatalf("a give to an account with a table here, without replace: %d", c)
	}
	if c := call(t, ts, "GET", "/api/state?table="+had.Table+"&owner="+account, nil, nil); c != 200 {
		t.Fatalf("the account's table after a refused give: %d", c)
	}
	c, got := give(map[string]any{"owner": visitor, "to": account, "replace": true})
	if c != 200 || got.Snapshot == nil || got.Snapshot.Owner != account || got.Table != st.Table || got.Hand != st.Hand {
		t.Fatalf("give: %d, table %s hand %d (had %s %d)", c, got.Table, got.Hand, st.Table, st.Hand)
	}
	if !reflect.DeepEqual(noSnap(got), noSnap(st)) {
		t.Fatalf("the table given is not the table as it was:\n%+v\n%+v", noSnap(got), noSnap(st))
	}
	if c := call(t, ts, "GET", "/api/state?owner="+visitor, nil, nil); c != 404 {
		t.Fatalf("the giver's table after: %d", c)
	}
	if c := call(t, ts, "GET", "/api/state?table="+had.Table+"&owner="+account, nil, nil); c != 404 {
		t.Fatalf("the table the account had: %d", c)
	}
	var next state
	if c := call(t, ts, "POST", "/api/next", map[string]any{"owner": account, "hand": got.Hand}, &next); c != 200 || next.Hand != got.Hand+1 || next.Table != st.Table {
		t.Fatalf("the account's next hand: %d, hand %d of %s", c, next.Hand, next.Table)
	}
	if c, _ := give(map[string]any{"owner": visitor, "to": account}); c != 404 {
		t.Fatalf("a second give: %d", c)
	}
	_, other := snapServer(t, 200)
	restore(t, other, next.Snapshot) // what the account keeps restores as theirs
	if c := call(t, other, "GET", "/api/state?owner="+account, nil, nil); c != 200 {
		t.Fatalf("the given table restored: %d", c)
	}
	_, plain, _ := seatServer(t, 200)
	openPlay(t, plain, visitor) // a table there to give: only the missing -snapshots refuses it
	if c := call(t, plain, "POST", "/api/give", map[string]any{"owner": visitor, "to": account, "replace": true}, nil); c != 404 {
		t.Fatalf("a give at a server without -snapshots: %d", c)
	}
	if c := call(t, plain, "GET", "/api/state?owner="+visitor, nil, nil); c != 200 {
		t.Fatalf("the giver's table after a refused give: %d", c)
	}
}

// api/reset starts the numbers again (hands, net, rebuys), the table
// going on as it was; one who sits down after counts from sitting down;
// a restored table keeps the reset.
func TestResetStats(t *testing.T) {
	_, ts := snapServer(t, 200)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 0, "to": "bot"}, fresh(&st))
	play := func(to int) {
		for st.Hand < to {
			if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
				t.Fatalf("next: %d", c)
			}
		}
	}
	play(5)
	if st.Reset != nil {
		t.Fatalf("a table never reset says %d", *st.Reset)
	}
	stacks := []int{}
	for _, x := range st.Seats {
		stacks = append(stacks, x.Stack)
	}
	if c := call(t, ts, "POST", "/api/reset", map[string]any{"table": st.Table, "owner": owner}, fresh(&st)); c != 200 {
		t.Fatalf("reset: %d", c)
	}
	if st.Reset == nil || *st.Reset != 5 || st.Hand != 5 {
		t.Fatalf("reset at hand %d: %v", st.Hand, st.Reset)
	}
	for c, x := range st.Seats {
		if x.Hands != 0 || x.Net != 0 || x.Rebuys != 0 || x.Stack != stacks[c] {
			t.Fatalf("chair %d after the reset: %+v (stack was %d)", c, x, stacks[c])
		}
	}
	if st.Snapshot == nil || st.Snapshot.Reset == nil {
		t.Fatal("a reset is a change: its answer has the snapshot, with the reset")
	}
	play(6)
	call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 2, "to": "bot"}, fresh(&st))
	play(8)
	for c, x := range st.Seats {
		if want := 3; c == 2 {
			want = 2 // sat down at hand 7, after the reset
			if x.Hands != want {
				t.Fatalf("chair 2, seated after the reset: %d hands", x.Hands)
			}
		} else if x.Hands != want {
			t.Fatalf("chair %d: %d hands since the reset", c, x.Hands)
		}
	}
	_, other := snapServer(t, 200)
	restore(t, other, st.Snapshot)
	var back state
	call(t, other, "GET", "/api/state?owner="+owner, nil, &back)
	nums := func(s state) (out [][4]any) {
		for _, x := range s.Seats {
			out = append(out, [4]any{x.Name, x.Hands, x.Net, x.Rebuys})
		}
		return out
	}
	if back.Reset == nil || *back.Reset != 5 || !reflect.DeepEqual(nums(back), nums(st)) {
		t.Fatalf("restored: reset %v\n%v\n%v", back.Reset, nums(back), nums(st))
	}
	if c := call(t, ts, "POST", "/api/reset", map[string]any{"table": st.Table}, nil); c != 400 {
		t.Fatalf("a reset by no owner: %d", c)
	}
	if c := call(t, ts, "POST", "/api/reset", map[string]any{"table": st.Table, "owner": "github:2"}, nil); c != 404 {
		t.Fatalf("a reset by another owner: %d", c)
	}
}

// A seat's note is cut to maxNote bytes however long its fault, and the
// log to maxLogBytes, oldest lines first, so the site can keep a snapshot
// (its MAX_SNAPSHOT, 64 KiB of UTF-8 JSON) even of a table whose every
// line is a longest note in 4-byte characters; a snapshot holds a copy of
// the notes as they were when it was taken, and restores with them; one
// with a longer note, or a longer log, is refused.
func TestNotesInSnapshots(t *testing.T) {
	s, ts := snapServer(t, 200)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	s.mu.Lock()
	tb := s.tables[st.Table]
	s.mu.Unlock()
	tb.mu.Lock()
	for i := range maxLog {
		tb.note(i+1, i%seats, "%s stopped: %s", "Mine v3", strings.Repeat("\U0001F600", 5000))
	}
	sn, err := tb.snapshot()
	note, last := tb.left[2], tb.lines[len(tb.lines)-1]
	tb.left[2], tb.lines[0].Note = "", "changed"
	tb.mu.Unlock()
	if err != nil {
		t.Fatal(err)
	}
	if len(note) > maxNote || len(note) < maxNote-6 || !utf8.ValidString(note) || !strings.HasPrefix(note, "Mine v3 stopped: ") {
		t.Fatalf("a long note: %d bytes, %.30q", len(note), note)
	}
	if n := logBytes(sn.Log); n > maxLogBytes || len(sn.Log) == maxLog || !reflect.DeepEqual(sn.Log[len(sn.Log)-1], last) {
		t.Fatalf("the log kept: %d lines, %d bytes, newest %+v", len(sn.Log), n, sn.Log[len(sn.Log)-1])
	}
	if b, _ := json.Marshal(sn); len(b) > 64<<10 {
		t.Fatalf("a snapshot of %d bytes: the site keeps at most 64 KiB", len(b))
	}
	if sn.Left[2] != note || sn.Log[0].Note == "changed" {
		t.Fatalf("the snapshot's notes changed with the table's: %.30q, %.30q", sn.Left[2], sn.Log[0].Note)
	}
	_, other := snapServer(t, 200)
	restore(t, other, &sn)
	var back state
	call(t, other, "GET", "/api/state?owner="+owner, nil, &back)
	if back.Seats[2].Left != note {
		t.Fatalf("the restored chair notice: %.30q", back.Seats[2].Left)
	}
	for _, spoil := range []func(*snapshot){
		func(x *snapshot) { x.Left = append([]string(nil), sn.Left...); x.Left[2] += "x" },
		func(x *snapshot) { x.Log = append(slices.Clone(sn.Log), sn.Log...) },       // each note fits; the log does not
		func(x *snapshot) { x.Log = slices.Repeat([]logLine{{Hand: 1}}, maxLog+1) }, // a few bytes, but more lines than maxLog
	} {
		long := sn
		long.Table = "0123456789abcdef"
		spoil(&long)
		_, third := snapServer(t, 200)
		if c := call(t, third, "POST", "/api/restore", map[string]any{"snapshot": long}, nil); c != http.StatusBadRequest {
			t.Fatalf("a snapshot with a note past maxNote, or a log past maxLogBytes or maxLog: %d", c)
		}
	}
}

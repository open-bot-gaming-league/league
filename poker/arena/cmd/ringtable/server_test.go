package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io/fs"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
	"testing/fstest"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func native(name string, b sdk.Bot) entrant {
	return entrant{Name: name, Seat: func() (sdk.Bot, error) { return b, nil }}
}

func serve(t *testing.T, s *server) *httptest.Server {
	t.Helper()
	ts := httptest.NewServer(s.handler(fstest.MapFS{"index.html": {Data: []byte("page")}}))
	t.Cleanup(ts.Close)
	return ts
}

// call sends a request and decodes the answer into out, returning the status.
func call(t *testing.T, ts *httptest.Server, method, path string, in, out any) int {
	t.Helper()
	var body bytes.Buffer
	if in != nil {
		json.NewEncoder(&body).Encode(in)
	}
	req, _ := http.NewRequest(method, ts.URL+path, &body)
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	if out != nil && res.StatusCode == 200 {
		if err := json.NewDecoder(res.Body).Decode(out); err != nil {
			t.Fatal(err)
		}
	}
	return res.StatusCode
}

func pool() []entrant {
	return []entrant{native("Random", session.Random{}), native("Caller", session.Caller{})}
}

// open opens a table with seed and checks its six chairs.
func open(t *testing.T, ts *httptest.Server, seed uint64) state {
	t.Helper()
	var st state
	if c := call(t, ts, "POST", "/api/new", map[string]any{"seed": fmt.Sprint(seed)}, &st); c != 200 {
		t.Fatalf("new: %d", c)
	}
	if st.Hand != 0 || len(st.Seats) != seats || st.Table == "" {
		t.Fatalf("a new table: hand %d, %d seats, id %q", st.Hand, len(st.Seats), st.Table)
	}
	return st
}

// checkHand checks the chips in a played hand add up.
func checkHand(t *testing.T, st state) {
	t.Helper()
	put, won, inPots := 0, 0, 0
	for _, s := range st.Seats {
		if s.Stack != s.Start-s.Put+s.Won {
			t.Fatalf("hand %d, chair %d: start %d - put %d + won %d != stack %d", st.Hand, s.Chair, s.Start, s.Put, s.Won, s.Stack)
		}
		if len(s.Cards) != 2 {
			t.Fatalf("hand %d, chair %d: cards %v", st.Hand, s.Chair, s.Cards)
		}
		put, won = put+s.Put, won+s.Won
	}
	for _, p := range st.Pots {
		inPots += p.Amount
	}
	if st.Returned != nil {
		inPots += st.Returned.Amount
	}
	if put != won || put != inPots {
		t.Fatalf("hand %d: put %d, won %d, in the pots and returned %d", st.Hand, put, won, inPots)
	}
	cost := 0
	for _, e := range st.Events {
		cost += e.Cost
	}
	for _, b := range st.Blinds {
		cost += b.Amount
	}
	if cost != put {
		t.Fatalf("hand %d: the blinds and events add %d chips, the seats put %d", st.Hand, cost, put)
	}
}

// A table plays hand after hand when asked, refuses a second ask for the
// same hand, and ends at its cap.
func TestWatchTable(t *testing.T) {
	ts := serve(t, newServer(pool(), 40, 4, time.Hour))
	st := open(t, ts, 5)
	seen := map[string]bool{}
	for _, s := range st.Seats {
		if seen[s.Name] {
			t.Fatalf("two seats named %q", s.Name)
		}
		seen[s.Name] = true
	}
	for k := 1; k <= 40; k++ {
		var next state
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &next); c != 200 {
			t.Fatalf("next at hand %d: %d", st.Hand, c)
		}
		if next.Hand != k {
			t.Fatalf("asked for hand %d, got %d", k, next.Hand)
		}
		checkHand(t, next)
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, nil); c != http.StatusConflict {
			t.Fatalf("a second ask for hand %d: %d", k, c)
		}
		st = next
	}
	var got state
	if call(t, ts, "GET", "/api/state?table="+st.Table, nil, &got); !reflect.DeepEqual(got, st) {
		t.Fatal("state differs from the last next")
	}
	if !st.Done {
		var end state
		call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &end)
		st = end
	}
	if !st.Done || st.Stopped != "cap" || st.Hand != 40 {
		t.Fatalf("after the cap: done %v (%s), hand %d", st.Done, st.Stopped, st.Hand)
	}
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, nil); c != http.StatusConflict {
		t.Fatalf("next after the end: %d", c)
	}
}

// The same seed plays the same hands, a seed past what a JavaScript number
// holds exactly included: it goes both ways as a decimal string.
func TestSeedReplays(t *testing.T) {
	ts := serve(t, newServer(pool(), 100, 4, time.Hour))
	const seed = "9007199254740993" // 2^53 + 1
	var runs [2][]state
	for r := range runs {
		var st state
		if c := call(t, ts, "POST", "/api/new", map[string]any{"seed": seed}, &st); c != 200 || fmt.Sprint(st.Seed) != seed {
			t.Fatalf("new with seed %s: %d, seed %v", seed, c, st.Seed)
		}
		id := st.Table
		for k := 1; k <= 10; k++ {
			if c := call(t, ts, "POST", "/api/next", map[string]any{"table": id, "hand": st.Hand}, &st); c != 200 || st.Hand != k {
				t.Fatalf("run %d, hand %d: %d, got hand %d", r, k, c, st.Hand)
			}
			st.Table = ""
			runs[r] = append(runs[r], st)
		}
	}
	if !reflect.DeepEqual(runs[0], runs[1]) {
		t.Fatal("two tables with one seed played different hands")
	}
	res, err := http.Post(ts.URL+"/api/new", "application/json", strings.NewReader(`{"seed": "x1"}`))
	if err != nil {
		t.Fatal(err)
	}
	res.Body.Close()
	if res.StatusCode != http.StatusBadRequest {
		t.Fatalf("a seed that is not a number: %d", res.StatusCode)
	}
	raw, err := http.Post(ts.URL+"/api/new", "application/json", strings.NewReader(`{"seed": "5"}`))
	if err != nil {
		t.Fatal(err)
	}
	defer raw.Body.Close()
	var wire map[string]any
	json.NewDecoder(raw.Body).Decode(&wire)
	if wire["seed"] != "5" {
		t.Fatalf("the seed on the wire: %#v", wire["seed"])
	}
}

// Bad requests: unknown tables, bodies, missing hands.
func TestRefusals(t *testing.T) {
	ts := serve(t, newServer(pool(), 100, 4, time.Hour))
	if c := call(t, ts, "GET", "/api/state?table=nope", nil, nil); c != http.StatusNotFound {
		t.Fatalf("state of no table: %d", c)
	}
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": "nope", "hand": 0}, nil); c != http.StatusNotFound {
		t.Fatalf("next of no table: %d", c)
	}
	st := open(t, ts, 3)
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table}, nil); c != http.StatusBadRequest {
		t.Fatalf("next without a hand: %d", c)
	}
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": 0, "x": 1}, nil); c != http.StatusBadRequest {
		t.Fatalf("an unknown field: %d", c)
	}
	var in info
	if call(t, ts, "GET", "/api/info", nil, &in); in.Seats != 6 || len(in.Pool) != 2 || in.BigBlind != session.BigBlind {
		t.Fatalf("info: %+v", in)
	}
}

// closer is a bot that counts its closes.
type closer struct {
	session.Caller
	closed *atomic.Int32
}

func (c closer) Close() error { c.closed.Add(1); return nil }

// The least recently used table closes when too many are open, and one
// idle too long closes when the next opens, with room to spare; a closed
// table's bots are closed.
func TestEviction(t *testing.T) {
	var closed atomic.Int32
	pool := []entrant{{Name: "C", Seat: func() (sdk.Bot, error) { return closer{closed: &closed}, nil }}}
	s := newServer(pool, 100, 2, time.Hour)
	clock := time.Unix(0, 0)
	s.now = func() time.Time { return clock }
	ts := serve(t, s)
	a := open(t, ts, 1)
	clock = clock.Add(time.Minute)
	b := open(t, ts, 2)
	clock = clock.Add(time.Minute)
	open(t, ts, 3)
	if c := call(t, ts, "GET", "/api/state?table="+a.Table, nil, nil); c != http.StatusNotFound {
		t.Fatalf("the oldest of three, with room for two: %d", c)
	}
	if c := call(t, ts, "GET", "/api/state?table="+b.Table, nil, nil); c != 200 {
		t.Fatalf("the second: %d", c)
	}
	waitClosed(t, &closed, seats)
	s.maxTables = 10
	clock = clock.Add(2 * time.Hour)
	open(t, ts, 4)
	if c := call(t, ts, "GET", "/api/state?table="+b.Table, nil, nil); c != http.StatusNotFound {
		t.Fatalf("an idle table: %d", c)
	}
	waitClosed(t, &closed, 3*seats)
}

// waitClosed waits for n closes: tables let go of close apart from the
// request that let them go.
func waitClosed(t *testing.T, closed *atomic.Int32, n int32) {
	t.Helper()
	for range 200 {
		if closed.Load() == n {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("%d bots closed, not %d", closed.Load(), n)
}

// slow plays slowly while its gate is shut.
type slow struct {
	session.Caller
	wait chan struct{}
}

func (b slow) Act(s sdk.State) sdk.Action { <-b.wait; return b.Caller.Act(s) }

// A table mid-hand holds up no other: while one plays a slow hand, another
// opens, and the open ones answer.
func TestSlowHandStallsNoOther(t *testing.T) {
	gate := make(chan struct{})
	pool := []entrant{{Name: "S", Seat: func() (sdk.Bot, error) { return slow{wait: gate}, nil }}}
	s := newServer(pool, 100, 2, time.Hour)
	ts := serve(t, s)
	a, b := open(t, ts, 1), open(t, ts, 2)
	done := make(chan int)
	go func() { done <- call(t, ts, "POST", "/api/next", map[string]any{"table": a.Table, "hand": 0}, nil) }()
	defer func() { close(gate); <-done }()
	time.Sleep(50 * time.Millisecond) // a is mid-hand, waiting at the gate
	others := make(chan string, 1)
	go func() {
		if c := call(t, ts, "GET", "/api/state?table="+b.Table, nil, nil); c != 200 {
			others <- fmt.Sprintf("the other table: %d", c)
			return
		}
		open(t, ts, 3) // crowds out a, the least recently asked: closing it waits for its hand, nothing else does
		if c := call(t, ts, "GET", "/api/state?table="+b.Table, nil, nil); c != 200 {
			others <- fmt.Sprintf("the other table, after: %d", c)
			return
		}
		others <- ""
	}()
	select {
	case msg := <-others:
		if msg != "" {
			t.Fatal(msg)
		}
	case <-time.After(time.Second):
		t.Fatal("the other tables were still waiting on one playing a hand after 1 s")
	}
}

// A wasm bot that stops for good stands up after the hand, and a draw from
// the pool takes its chair under its own name.
func TestWasmSeatsAndStandUp(t *testing.T) {
	if testing.Short() {
		t.Skip("builds wasm guests")
	}
	var pool []entrant
	for _, g := range []struct{ name, dir string }{{"Seats", "../../testdata/guests/seats"}, {"Burn", "../../testdata/guests/fuelburn"}} {
		wasm, err := session.Build(g.dir)
		if err != nil {
			t.Fatal(err)
		}
		p, err := arena.Compile(wasm)
		if err != nil {
			t.Fatal(err)
		}
		pool = append(pool, entrant{Name: g.name, Seat: func() (sdk.Bot, error) { return session.Seat(p, nil) }})
	}
	ts := serve(t, newServer(pool, 100, 4, time.Hour))
	st := open(t, ts, 9)
	stood := false
	for range 30 {
		call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &st)
		checkHand(t, st)
		for _, s := range st.Seats {
			stood = stood || s.Fault != ""
		}
	}
	if !stood {
		t.Fatal("no seat faulted in 30 hands with a fuel burner in the pool")
	}
}

// ring deals a hand from card names and plays moves on it: seat, kind, to.
func ring(t *testing.T, stacks []int, cards string, moves ...[3]int) *engine.RingHand {
	t.Helper()
	var cs []engine.Card
	for _, f := range bytes.Fields([]byte(cards)) {
		c, err := engine.ParseCard(string(f))
		if err != nil {
			t.Fatal(err)
		}
		cs = append(cs, c)
	}
	h, err := engine.NewRingHand(stacks, 0, 50, 100, cs)
	if err != nil {
		t.Fatal(err)
	}
	for _, m := range moves {
		if h.ToAct() != m[0] {
			t.Fatalf("seat %d to act, not %d", h.ToAct(), m[0])
		}
		if err := h.Play(engine.ActionKind(m[1]), m[2]); err != nil {
			t.Fatal(err)
		}
	}
	return h
}

const deal = "2c 3d 4h 5s 6c 7d 8h 9s Tc Jd Qh Ks Ac"

// A short all-in makes a side pot the folded seat's chips are in; a bet no
// one called is returned, not a pot.
func TestPots(t *testing.T) {
	f, c, b := int(engine.ActFold), int(engine.ActCall), int(engine.ActBet)
	// Button 0; 1 posts 50, 2 posts 100, 3 acts first.
	h := ring(t, []int{1000, 1000, 1000, 300}, deal,
		[3]int{3, b, 300}, // all-in
		[3]int{0, b, 800},
		[3]int{1, f, 0},
		[3]int{2, f, 0})
	ps, ret := pots(h)
	want := []pot{{Amount: 50 + 100 + 300 + 300, Eligible: []int{0, 3}}}
	if !reflect.DeepEqual(ps, want) || ret == nil || *ret != (blind{Seat: 0, Amount: 500}) {
		t.Fatalf("pots %+v, returned %+v", ps, ret)
	}
	// Two all-ins below a call: a main pot and a side pot.
	h = ring(t, []int{1000, 1000, 1000, 300}, deal,
		[3]int{3, b, 300},
		[3]int{0, b, 1000},
		[3]int{1, c, 1000},
		[3]int{2, f, 0})
	ps, ret = pots(h)
	want = []pot{{Amount: 300*3 + 100, Eligible: []int{0, 1, 3}}, {Amount: 700 * 2, Eligible: []int{0, 1}}}
	if !reflect.DeepEqual(ps, want) || ret != nil {
		t.Fatalf("pots %+v, returned %+v", ps, ret)
	}
}

// The first wager of a round after the flop is a bet; before the flop the
// big blind has opened, so every wager is a raise.
func TestEventKinds(t *testing.T) {
	ch, c, b := int(engine.ActCheck), int(engine.ActCall), int(engine.ActBet)
	h := ring(t, []int{1000, 1000, 1000, 1000}, deal,
		[3]int{3, b, 300}, [3]int{0, c, 300}, [3]int{1, c, 300}, [3]int{2, c, 300},
		[3]int{1, ch, 0}, [3]int{2, b, 200}, [3]int{3, b, 600})
	var got []string
	for _, e := range events(h) {
		got = append(got, e.Kind)
	}
	if want := []string{"raise", "call", "call", "call", "check", "bet", "raise"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("%v, want %v", got, want)
	}
}

// The page and every file it loads are in the binary: its scripts, the
// card faces for every card the engine names, the back and the mark.
func TestPageServed(t *testing.T) {
	page, err := fs.Sub(static, "static")
	if err != nil {
		t.Fatal(err)
	}
	ts := httptest.NewServer(newServer(pool(), 10, 4, time.Hour).handler(page))
	defer ts.Close()
	paths := []string{"/", "/health", "/ring.js", "/ring.css", "/cardmotion.js", "/sizing.js", "/logo.svg", "/cards/back.svg"}
	for c := range engine.Card(52) {
		n := c.String()
		paths = append(paths, "/cards/"+n[:1]+strings.ToUpper(n[1:])+".svg")
	}
	for _, p := range paths {
		res, err := http.Get(ts.URL + p)
		if err != nil {
			t.Fatal(err)
		}
		res.Body.Close()
		if res.StatusCode != 200 {
			t.Errorf("%s: %d", p, res.StatusCode)
		}
	}
}

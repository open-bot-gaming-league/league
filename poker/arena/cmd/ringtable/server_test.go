package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io/fs"
	"log/slog"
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
	call(t, ts, "GET", "/api/state?table="+st.Table, nil, &got)
	if lines := got.Log; len(lines) != min(st.Hand, maxLog) || lines[len(lines)-1].Hand != st.Hand {
		t.Fatalf("a state read's log: %d lines for %d hands", len(lines), st.Hand)
	}
	if got.Log = nil; !reflect.DeepEqual(got, st) {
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
	s := newServer(pool, 100, 4, time.Hour)
	var logged bytes.Buffer
	s.log = slog.New(slog.NewJSONHandler(&logged, nil))
	ts := serve(t, s)
	owner := "github:4242" // a table with a person keeps its owner: no line may name it
	st := openPlay(t, ts, owner)
	stood := map[string]bool{} // each fault the page showed, with the chair and the name it showed it at
	for range 30 {
		st = playHand(t, ts, st, owner)
		for _, s := range st.Seats {
			if s.Fault != "" {
				stood[fmt.Sprint(s.Chair, " ", s.Name, " ", s.Fault)] = true
			}
		}
	}
	if len(stood) == 0 {
		t.Fatal("no seat faulted in 30 hands with a fuel burner in the pool")
	}
	// Each fault is one log line, with the table, the chair the burner sat
	// in and its name there, and the fault's kind and hand.
	// The seats that have stood up so far (a bot that faulted in the last
	// hand stands up before the next): one line each.
	s.mu.Lock()
	tb := s.tables[st.Table]
	s.mu.Unlock()
	tb.mu.Lock()
	up, want := map[string]bool{}, map[string][2]int{}
	for _, e := range tb.t.Result().Entries {
		if e.Fault != nil {
			up[fmt.Sprint(e.Chair, " ", e.Player.(*player).name, " ", e.Fault.String())] = true
			want[e.Player.(*player).name+" stopped: "+e.Fault.String()] = [2]int{e.Chair, e.To}
		}
	}
	tb.mu.Unlock()
	faults := logLines(t, &logged, "seat fault")
	if len(up) == 0 || len(faults) != len(up) {
		t.Fatalf("%d fault lines for the %d seats that stood up:\n%s", len(faults), len(up), logged.String())
	}
	for _, l := range faults {
		bot, _ := l["bot"].(string)
		kind, _ := l["fault"].(string)
		f := arena.Fault{Kind: arena.FaultKind(kind), Decision: int(l["decision"].(float64)), Hand: int(l["hand"].(float64)),
			Detail: l["detail"].(string)}
		if l["table"] != st.Table || !strings.HasPrefix(bot, "Burn") || f.Hand < 1 ||
			(f.Kind != arena.FaultMatchFuel && f.Kind != arena.FaultDecisionFuel) ||
			!stood[fmt.Sprint(l["seat"], " ", bot, " ", f.String())] || !up[fmt.Sprint(l["seat"], " ", bot, " ", f.String())] {
			t.Fatalf("a fault line that is not a seat that stood up as the page showed it (chair, name, fault): %v\nshown: %v", l, stood)
		}
	}
	noOwner(t, &logged, owner)
	// The hand log notes each one ("<name> stopped: <fault>"), and its chair
	// shows the latest to the owner until they say who holds the chair.
	var read state
	call(t, ts, "GET", "/api/state?owner="+owner, nil, &read)
	notes, left := map[string]bool{}, -1
	for _, l := range read.Log {
		if l.Note != "" {
			notes[l.Note] = true
		}
	}
	if len(read.Log) != maxLog {
		t.Fatalf("%d log lines kept after 30 hands and their faults", len(read.Log))
	}
	for note, at := range want {
		c := at[0]
		if at[1] <= read.Log[0].Hand { // older than the lines kept (the first hand kept may be cut part way)
			continue
		}
		if !notes[note] {
			t.Fatalf("no note %q (chair %d, to hand %d; first line hand %d) in the log: %v", note, c, at[1], read.Log[0].Hand, len(notes))
		}
		if read.Seats[c].Left != "" {
			left = c
		}
	}
	if left < 0 {
		t.Fatalf("no chair shows who stopped there: %+v", read.Seats)
	}
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"owner": owner, "chair": left, "to": "bot"}, fresh(&read)); c != 200 {
		t.Fatalf("chair %d to a bot: %d", left, c)
	}
	if read.Seats[left].Left != "" {
		t.Fatalf("chair %d's notice after its owner seated a bot: %q", left, read.Seats[left].Left)
	}
}

// A table that ends logs it once: its id, why it stopped, and its hands.
// No line names its owner (a table with a person keeps one).
func TestTableEndLogged(t *testing.T) {
	s, ts := playServer(t, 3)
	var logged bytes.Buffer
	s.log = slog.New(slog.NewJSONHandler(&logged, nil))
	owner := "github:4242"
	st := openPlay(t, ts, owner)
	for !st.Done {
		st = playHand(t, ts, st, owner)
	}
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, nil) // 409: ended
	if st.Stopped != "cap" || st.Hand != 3 {
		t.Fatalf("the table after its cap: stopped %q, hand %d", st.Stopped, st.Hand)
	}
	ends := logLines(t, &logged, "table end")
	if len(ends) != 1 || ends[0]["table"] != st.Table || ends[0]["stopped"] != "cap" || ends[0]["hands"] != float64(3) {
		t.Fatalf("the end lines: %v", ends)
	}
	noOwner(t, &logged, owner)
}

// playHand deals the owner's play table its next hand and plays it out,
// the person checking or folding.
func playHand(t *testing.T, ts *httptest.Server, st state, owner string) state {
	t.Helper()
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, &st); c != 200 {
		t.Fatalf("next after hand %d: %d", st.Hand, c)
	}
	for !st.Over {
		kind := "fold"
		if st.Legal.Check {
			kind = "check"
		}
		m := map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand, "step": st.Step, "kind": kind}
		if c := call(t, ts, "POST", "/api/act", m, &st); c != 200 {
			t.Fatalf("hand %d: %v: %d", st.Hand, m, c)
		}
	}
	return st
}

// noOwner fails if a log line has an owner field or a value that holds
// owner (the whole account id: a table id, being hex, never does).
func noOwner(t *testing.T, b *bytes.Buffer, owner string) {
	t.Helper()
	for _, l := range logLines(t, b, "") {
		for k, v := range l {
			if s, _ := v.(string); k == "owner" || strings.Contains(s, owner) {
				t.Fatalf("a log line names the owner: %v", l)
			}
		}
	}
}

// A table id may hold the owner's digits: only the account id counts.
func TestNoOwnerIsExact(t *testing.T) {
	b := bytes.NewBufferString(`{"msg":"table end","table":"00424242ff","stopped":"cap","hands":3}` + "\n")
	noOwner(t, b, "github:4242")
}

// logLines is the JSON lines in b whose msg is msg; every line for "".
func logLines(t *testing.T, b *bytes.Buffer, msg string) []map[string]any {
	t.Helper()
	var out []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(b.String()), "\n") {
		var l map[string]any
		if err := json.Unmarshal([]byte(line), &l); err != nil {
			t.Fatalf("a log line that is not JSON: %q", line)
		}
		if msg == "" || l["msg"] == msg {
			out = append(out, l)
		}
	}
	return out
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

// closingShover is a shover that counts its closes.
type closingShover struct {
	shover
	closed *atomic.Int32
}

func (c closingShover) Close() error { c.closed.Add(1); return nil }

// shover goes all in whenever it can, so that seats go bust often.
type shover struct{}

func (shover) Act(s sdk.State) sdk.Action {
	if s.Legal.CanRaise() {
		return sdk.Action{Kind: sdk.Raise, To: s.Legal.MaxTo}
	}
	return s.CheckOrCall()
}

// tiring is a shover that stops for good after its nth decision, as a bot
// that runs past its deadline does: a fresh one each time it is seated.
type tiring struct {
	shover
	n, acted int
	closed   *atomic.Int32
}

func (b *tiring) Act(s sdk.State) sdk.Action { b.acted++; return b.shover.Act(s) }

func (b *tiring) Fault() *arena.Fault {
	if b.acted < b.n {
		return nil
	}
	return &arena.Fault{Kind: arena.FaultDeadline, Decision: b.acted, Detail: "a test bot that tires"}
}

func (b *tiring) Close() error { b.closed.Add(1); return nil }

// tired is a pool bot that stops for good after n decisions.
func tired(name string, n int, closed *atomic.Int32) entrant {
	return entrant{Name: name, Seat: func() (sdk.Bot, error) { return &tiring{n: n, closed: closed}, nil }}
}

// At a watch table a bot that goes bust buys in again in place: the same
// bot in the same chair, its rebuys up by one, its net still counting what
// it lost. No bot stands up.
func TestBustedBotsRebuyInPlace(t *testing.T) {
	var closed atomic.Int32
	ts := serve(t, newServer([]entrant{native("Shove", closingShover{closed: &closed}), native("Caller", session.Caller{})}, 60, 4, time.Hour))
	st := open(t, ts, 9)
	rebought, chairs := 0, map[int]bool{}
	for !st.Done {
		var next state
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &next); c != 200 {
			t.Fatalf("next at hand %d: %d", st.Hand, c)
		}
		for c, s := range next.Seats {
			was := st.Seats[c]
			if s.Name != was.Name {
				t.Fatalf("hand %d chair %d: %s became %s", next.Hand, c, was.Name, s.Name)
			}
			if next.Hand == st.Hand { // the end: the last hand again
				continue
			}
			if st.Hand > 0 && was.Stack == 0 {
				if s.Rebuys != was.Rebuys+1 || s.Start != session.BuyIn || s.Hands != was.Hands+1 {
					t.Fatalf("hand %d chair %d: %s busted, then rebuys %d (was %d), start %d, hands %d (was %d)",
						next.Hand, c, s.Name, s.Rebuys, was.Rebuys, s.Start, s.Hands, was.Hands)
				}
				rebought++
				chairs[c] = true
			} else if st.Hand > 0 && s.Rebuys != was.Rebuys {
				t.Fatalf("hand %d chair %d: %s rebought with %d chips left", next.Hand, c, s.Name, was.Stack)
			}
			if next.Over && s.Net != s.Stack+s.Off-session.BuyIn*(1+s.Rebuys) {
				t.Fatalf("hand %d chair %d: net %d, stack %d off %d rebuys %d", next.Hand, c, s.Net, s.Stack, s.Off, s.Rebuys)
			}
		}
		st = next
	}
	if rebought < 3 || !chairs[0] {
		t.Fatalf("%d rebuys, in chairs %v: the test covers too little (chair 0 included)", rebought, chairs)
	}
	if n := closed.Load(); n != 0 {
		t.Fatalf("%d bots closed before the table ended: a bot stood up", n)
	}
	lost := false
	for _, s := range st.Seats {
		lost = lost || s.Rebuys > 0 && s.Net < 0
	}
	if !lost {
		t.Fatal("no seat that rebought shows a loss: the test covers too little")
	}
}

// At a watch table a bot that stops for good stands up and a fresh bot from
// the pool, under a name not yet used, takes its chair with a buy-in; the
// one that stood up is closed as it goes.
func TestFaultedBotsAreReplaced(t *testing.T) {
	var closed atomic.Int32
	ts := serve(t, newServer([]entrant{tired("Tire", 6, &closed), native("Caller", session.Caller{})}, 60, 4, time.Hour))
	st := open(t, ts, 9)
	names := map[string]bool{}
	for _, s := range st.Seats {
		names[s.Name] = true
	}
	replaced, chairs := 0, map[int]bool{}
	for !st.Done {
		var next state
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &next); c != 200 {
			t.Fatalf("next at hand %d: %d", st.Hand, c)
		}
		for c, s := range next.Seats {
			if s.Name == st.Seats[c].Name {
				continue
			}
			if st.Seats[c].Fault == "" || names[s.Name] || s.Hands != 1 || s.Start != session.BuyIn {
				t.Fatalf("hand %d chair %d: %s (fault %q) became %s, %d hands from %d chips",
					next.Hand, c, st.Seats[c].Name, st.Seats[c].Fault, s.Name, s.Hands, s.Start)
			}
			names[s.Name], chairs[c] = true, true
			replaced++
			if int(closed.Load()) < replaced { // closed when it stood up, not when the table goes
				t.Fatalf("hand %d: %s stood up but %d of %d were closed", next.Hand, st.Seats[c].Name, closed.Load(), replaced)
			}
		}
		st = next
	}
	if replaced < 3 {
		t.Fatalf("%d bots replaced, in chairs %v: the test covers too little", replaced, chairs)
	}
}

// A bot that stands up is replaced by one from the pool not at the table
// (the one that stood up is no longer there): no table seats a bot twice. Its new name
// may be "Shove2 2" (names are not reused), but never a second "Shove2"
// beside the first.
func TestReplacementsAreNotAtTheTable(t *testing.T) {
	var closed atomic.Int32
	var pool []entrant
	for i := range 4 {
		pool = append(pool, tired(fmt.Sprintf("Shove%d", i), 4+i, &closed))
	}
	for i := range 3 {
		pool = append(pool, native(fmt.Sprintf("Caller%d", i), session.Caller{}))
	}
	replaced := 0
	for seed := 1; seed <= 12; seed++ {
		// Seven bots, one to spare; then six, where the spare is the one
		// that stood up.
		ts := serve(t, newServer(pool[:6+seed%2], 60, 4, time.Hour))
		st := open(t, ts, uint64(seed))
		for {
			bots := map[string]int{}
			for c, s := range st.Seats {
				bot, _, _ := strings.Cut(s.Name, " ")
				if d, ok := bots[bot]; ok {
					t.Fatalf("seed %d hand %d: %s in chairs %d and %d", seed, st.Hand, bot, d, c)
				}
				bots[bot] = c
			}
			if st.Done {
				break
			}
			var next state
			if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &next); c != 200 {
				t.Fatalf("next at hand %d: %d", st.Hand, c)
			}
			for c, s := range next.Seats {
				if s.Name != st.Seats[c].Name {
					replaced++
				}
			}
			st = next
		}
	}
	if replaced < 10 {
		t.Fatalf("%d bots replaced over twelve tables: the test covers too little", replaced)
	}
}

// A bot whose data is missing faults at its load and stands up before its
// first hand. At a watch table of the whole pool, the only bot not at the
// table is then the one that failed: it is not drawn again, and a bot
// that loads takes the chair, twice at the table if it must, rather than
// the table ending on ten failed loads.
func TestABotThatFailsToLoadIsNotDrawnAgain(t *testing.T) {
	var closed atomic.Int32
	var pool []entrant
	for i := range 5 {
		pool = append(pool, native(fmt.Sprintf("Shove%d", i), closingShover{closed: &closed}))
	}
	var starts atomic.Int32
	pool = append(pool, entrant{Name: "Unloaded", Seat: func() (sdk.Bot, error) { starts.Add(1); return unloaded{}, nil }})
	ts := serve(t, newServer(pool, 20, 4, time.Hour))
	st := open(t, ts, 3)
	for !st.Done {
		var next state
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &next); c != 200 {
			t.Fatalf("next at hand %d: %d", st.Hand, c)
		}
		for c, s := range next.Seats {
			if strings.HasPrefix(s.Name, "Unloaded") && next.Hand > 0 {
				t.Fatalf("hand %d: %s in chair %d", next.Hand, s.Name, c)
			}
		}
		st = next
	}
	if st.Stopped != "cap" || st.Hand != 20 {
		t.Fatalf("the table stopped %q at hand %d", st.Stopped, st.Hand)
	}
	if n := starts.Load(); n != 1 { // drawn again, it would load again: Sturgeon's blueprint is 163 MB
		t.Fatalf("the bot that failed to load was started %d times", n)
	}
}

// unloaded is a bot whose load failed, as a module's with its data missing.
type unloaded struct{ session.Caller }

func (unloaded) Fault() *arena.Fault {
	return &arena.Fault{Kind: arena.FaultKind("start"), Detail: "open /data/x.bin: no such file"}
}

// The owner gives two chairs to random bots from the pool before every
// deal, at a table where bots stop for good: the draw leaves out the bot it
// replaces and counts the bot queued for the other chair, so no hand seats
// a bot twice. (A fault's draw comes after the queued bots sit down.) Pools of seven (one to spare) and of six (the spare is
// the bot leaving).
func TestOwnerChangesAndFaultsSeatNoBotTwice(t *testing.T) {
	var closed atomic.Int32
	var pool []entrant
	for i := range 7 {
		pool = append(pool, tired(fmt.Sprintf("Shove%d", i), 3+i%3, &closed))
	}
	const owner = "github:1"
	changed := 0
	for seed := uint64(1); seed <= 12; seed++ {
		s := newServer(pool[:6+seed%2], 40, 4, time.Hour)
		s.seed = func() uint64 { return seed }
		ts := serve(t, s)
		st := openWatch(t, ts, owner)
		for !st.Done {
			if st.Hand > 0 { // two chairs: the second draw must count the bot queued for the first
				st = chairTo(t, ts, st, owner, st.Hand%seats, "bot")
				st = chairTo(t, ts, st, owner, (st.Hand+3)%seats, "bot")
				changed += 2
			}
			if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
				t.Fatalf("seed %d: next at hand %d: %d", seed, st.Hand, c)
			}
			bots := map[string]int{}
			for c, s := range st.Seats {
				bot, _, _ := strings.Cut(s.Name, " ")
				if d, ok := bots[bot]; ok {
					t.Fatalf("seed %d hand %d: %s in chairs %d and %d", seed, st.Hand, bot, d, c)
				}
				bots[bot] = c
			}
		}
	}
	if changed < 100 {
		t.Fatalf("%d owner changes: the test covers too little", changed)
	}
}

// An arrival cancelled after another chair's random draw gives its chair
// back to the bot sitting there, which that draw was free to pick (the
// chair was the owner's at the next hand). Before the deal the table draws
// that chair again, so the hand seats no bot twice.
func TestACancelledArrivalSeatsNoBotTwice(t *testing.T) {
	var pool []entrant
	for i := range 6 {
		pool = append(pool, native(fmt.Sprintf("Fish%d", i), session.Caller{}))
	}
	const owner = "github:1"
	for seed := uint64(1); seed <= 32; seed++ {
		s := newServer(pool, 10, 4, time.Hour)
		s.seed = func() uint64 { return seed }
		ts := serve(t, s)
		st := openWatch(t, ts, owner)
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
			t.Fatalf("first deal: %d", c)
		}
		st = chairTo(t, ts, st, owner, 1, "me")
		if !st.Arriving {
			t.Fatal("the owner is not arriving in chair 1")
		}
		st = chairTo(t, ts, st, owner, 0, "bot")
		st = chairTo(t, ts, st, owner, 1, "bot") // the arrival cancelled: chair 1 keeps its bot
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st)); c != 200 {
			t.Fatalf("deal: %d", c)
		}
		bots := map[string]int{}
		for c, s := range st.Seats {
			bot, _, _ := strings.Cut(s.Name, " ")
			if d, ok := bots[bot]; ok {
				t.Fatalf("seed %d hand %d: %s in chairs %d and %d", seed, st.Hand, bot, d, c)
			}
			bots[bot] = c
		}
	}
}

// A seat holding more than 400 bb between hands starts the next at 400 bb
// with the rest off the table: the state shows it, and its net counts it.
func TestStacksCappedAt400BB(t *testing.T) {
	var closed atomic.Int32
	ts := serve(t, newServer([]entrant{native("Shove", closingShover{closed: &closed}), native("Caller", session.Caller{})}, 60, 4, time.Hour))
	st := open(t, ts, 9)
	capped := 0
	for !st.Done {
		var next state
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "hand": st.Hand}, &next); c != 200 {
			t.Fatalf("next at hand %d: %d", st.Hand, c)
		}
		for c, s := range next.Seats {
			was := st.Seats[c]
			if s.Name != was.Name || st.Hand == 0 || !st.Over || next.Hand != st.Hand+1 {
				continue
			}
			want, moved := was.Stack, 0
			if was.Stack > session.Cap {
				want, moved = session.Cap, was.Stack-session.Cap
				capped++
			}
			if was.Stack > 0 && (s.Start != want || s.Off != was.Off+moved) {
				t.Fatalf("hand %d chair %d: ended %d with %d off, began %d with %d off", next.Hand, c, was.Stack, was.Off, s.Start, s.Off)
			}
			if next.Over && s.Net != s.Stack+s.Off-session.BuyIn*(1+s.Rebuys) {
				t.Fatalf("hand %d chair %d: net %d of %d in play and %d off", next.Hand, c, s.Net, s.Stack, s.Off)
			}
		}
		st = next
	}
	if capped == 0 {
		t.Fatal("no seat passed 400 bb: the test covers nothing")
	}
}

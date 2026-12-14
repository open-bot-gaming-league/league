package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io/fs"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// files serves a version's files as a bucket's signed URLs would: each
// at its own path, with a signature in the query, counting the requests
// for each. With gate, each request waits for it to close.
type files struct {
	once sync.Once
	mu   sync.Mutex
	at   map[string][]byte
	got  map[string]int
	gate chan struct{}
	ts   *httptest.Server
}

func serveFiles(t *testing.T) *files {
	f := &files{at: map[string][]byte{}, got: map[string]int{}}
	f.ts = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if f.gate != nil {
			<-f.gate
		}
		if r.URL.Path == "/moved" { // somewhere else, which serves a file: a client that follows it gets one
			http.Redirect(w, r, "/target?sig=secret", http.StatusFound)
			return
		}
		f.mu.Lock()
		b, ok := f.at[r.URL.Path]
		f.got[r.URL.Path]++
		f.mu.Unlock()
		if !ok || r.URL.Query().Get("sig") != "secret" {
			http.NotFound(w, r)
			return
		}
		w.Write(b)
	}))
	t.Cleanup(f.ts.Close)
	t.Cleanup(f.open) // first: a test that failed while gated would leave its requests waiting
	f.put("/target", []byte("moved here"))
	return f
}

// open lets the gated requests through, once.
func (f *files) open() {
	f.once.Do(func() {
		if f.gate != nil {
			close(f.gate)
		}
	})
}

// put serves b at path, and answers its signed URL.
func (f *files) put(path string, b []byte) string {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.at[path] = b
	return f.ts.URL + path + "?sig=secret"
}

var (
	guestOnce sync.Once
	guestWasm = map[string][]byte{}
	guestErr  error
)

// guest is a ring module of the test guests (or a bot's package dir),
// built once for the package's tests.
func guest(t *testing.T, dir string) []byte {
	t.Helper()
	if testing.Short() {
		t.Skip("builds wasm guests")
	}
	guestOnce.Do(func() {
		for _, d := range []string{"../../testdata/guests/seats", "../../testdata/guests/ctorerr", "../../guests/tgen"} {
			b, err := session.Build(d)
			if err != nil {
				guestErr = err
				return
			}
			guestWasm[d] = b
		}
	})
	if guestErr != nil {
		t.Fatal(guestErr)
	}
	return guestWasm[dir]
}

const seatsGuest = "../../testdata/guests/seats"

// versionOf is a version of wasm (with the data files in dir, if any)
// served from f under tag, with the peak given.
func versionOf(t *testing.T, f *files, name, tag string, wasm []byte, dir string) version {
	t.Helper()
	v := version{Name: name, Module: session.ModuleSHA(wasm), Peak: 8 << 20,
		Files: &versionFiles{Module: f.put("/bots/"+tag+".wasm", wasm)}}
	if dir != "" {
		sys := os.DirFS(dir)
		data, err := session.DataSHA(sys)
		if err != nil {
			t.Fatal(err)
		}
		v.Data, v.Files.Data = data, map[string]string{}
		fs.WalkDir(sys, ".", func(p string, d fs.DirEntry, err error) error {
			if err == nil && !d.IsDir() {
				b, _ := fs.ReadFile(sys, p)
				v.Files.Data[p] = f.put("/data/"+tag+"/"+p, b)
			}
			return err
		})
	}
	return v
}

// versionServer is a play server that keeps versions' files in a folder
// of the test's, logging to logged.
func versionServer(t *testing.T) (*server, *httptest.Server, *bytes.Buffer) {
	s, ts, _ := seatServer(t, 200)
	var logged bytes.Buffer
	s.log = slog.New(slog.NewJSONHandler(&logged, nil))
	s.versions.Log = s.log
	s.versions.Work = t.TempDir()
	local := newURLSource(maxFile)
	local.local = true // the test's file server is http on this machine
	s.versions.Source = local
	s.snapshots = true // only the ring service seats versions
	return s, ts, &logged
}

func toVersion(t *testing.T, ts *httptest.Server, st state, owner string, c int, v version) (state, int) {
	t.Helper()
	var got state
	code := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": c, "to": "version", "version": v}, &got)
	return got, code
}

// loaded waits for the server's loads, with a deadline.
func loaded(t *testing.T, s *server) {
	t.Helper()
	done := make(chan struct{})
	go func() { s.loading.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(2 * time.Minute):
		t.Fatal("a version never finished loading")
	}
}

// A chair given to a coach's version shows it loading, while the bot
// there plays on; the version's files come down once each, two chairs of
// it included, and from the next hand after it has loaded it sits and
// plays, with its data.
func TestAVersionSitsFromItsURLs(t *testing.T) {
	f := serveFiles(t)
	s, ts, logged := versionServer(t)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v3", "mine3", guest(t, "../../guests/tgen"), "../../guests/tgen/animals/badger")
	f.gate = make(chan struct{})
	st, code := toVersion(t, ts, st, owner, 2, v)
	if code != 200 || st.Seats[2].Loading != "Mine v3" || st.Seats[2].Name == "Mine v3" {
		t.Fatalf("chair 2 given to a version: %d, loading %q, sitting %q", code, st.Seats[2].Loading, st.Seats[2].Name)
	}
	st, code = toVersion(t, ts, st, owner, 4, v)
	if code != 200 || st.Seats[4].Loading != "Mine v3 2" {
		t.Fatalf("chair 4 given to the same version: %d, loading %q", code, st.Seats[4].Loading)
	}
	// While it loads, the next hand is not dealt: the same hand again.
	var held state
	if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, &held); c != 200 || held.Hand != st.Hand || held.Snapshot != nil {
		t.Fatalf("next while a version loads: %d, hand %d (had %d)", c, held.Hand, st.Hand)
	}
	f.open()
	loaded(t, s)
	st = toOwnersTurn(t, ts, st, owner, 0)
	for _, c := range []int{2, 4} {
		if want := map[int]string{2: "Mine v3", 4: "Mine v3 2"}[c]; st.Seats[c].Name != want || st.Seats[c].Loading != "" || st.Seats[c].Fault != "" {
			t.Fatalf("chair %d once loaded: %+v", c, st.Seats[c])
		}
	}
	for p, n := range f.got {
		if n != 1 {
			t.Fatalf("%s came down %d times", p, n)
		}
	}
	if strings.Contains(logged.String(), "did not load") {
		t.Fatalf("a version that loads logged it did not: %s", logged)
	}
	for range 3 {
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	if st.Seats[2].Name != "Mine v3" || st.Seats[2].Hands < 2 {
		t.Fatalf("the version did not play on: %+v", st.Seats[2])
	}
}

// keptFiles is what the server keeps of versions' files: modules, the
// league's artifacts and data folders.
func keptFiles(s *server) []string {
	var got []string
	for _, sub := range []string{"modules", "native", "data"} {
		es, _ := os.ReadDir(filepath.Join(s.versions.Work, sub))
		for _, e := range es {
			got = append(got, sub+"/"+e.Name())
		}
	}
	return got
}

// toSitting deals on until chair c is sat by name, at the owner's turn.
func toSitting(t *testing.T, ts *httptest.Server, st state, owner string, c int, name string) state {
	t.Helper()
	st = toOwnersTurn(t, ts, st, owner, 0)
	for k := 0; st.Seats[c].Name != name; k++ {
		if k > 20 {
			t.Fatalf("chair %d never sat %q: %+v", c, name, st.Seats[c])
		}
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	return st
}

// A version a chair is given and then given away is let go of once its
// seat has closed: its files are deleted, and the server keeps on disk
// what it kept before, however often it comes and goes; each time it
// comes back its files come down again. While another chair still sits
// it, its files stay, and that chair plays on with its data. The table's
// end lets go of the last.
func TestAVersionNoChairHoldsIsLetGo(t *testing.T) {
	f := serveFiles(t)
	s, ts, logged := versionServer(t)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v3", "mine3", guest(t, "../../guests/tgen"), "../../guests/tgen/animals/badger")
	for round := 1; round <= 3; round++ {
		var code int
		if st, code = toVersion(t, ts, st, owner, 2, v); code != 200 {
			t.Fatalf("round %d: chair 2 to the version: %d", round, code)
		}
		loaded(t, s)
		st = toSitting(t, ts, st, owner, 2, "Mine v3")
		if got := keptFiles(s); len(got) != 2 {
			t.Fatalf("round %d, seated: kept %v", round, got)
		}
		st = chairTo(t, ts, st, owner, 2, "bot")
		for st.Seats[2].Name == "Mine v3" {
			st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
		}
		if got := keptFiles(s); len(got) != 0 {
			t.Fatalf("round %d, given away: kept %v", round, got)
		}
		if n := f.got["/bots/mine3.wasm"]; n != round {
			t.Fatalf("round %d: the module came down %d times", round, n)
		}
	}
	if n := strings.Count(logged.String(), "version's files deleted"); n != 3 {
		t.Fatalf("%d deletions logged, want 3: %s", n, logged)
	}

	// Two chairs of it: one given away keeps it for the other.
	st, _ = toVersion(t, ts, st, owner, 2, v)
	st, _ = toVersion(t, ts, st, owner, 4, v)
	loaded(t, s)
	st = toSitting(t, ts, st, owner, 4, "Mine v3 2")
	st = chairTo(t, ts, st, owner, 2, "bot")
	for st.Seats[2].Name == "Mine v3" {
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	hands := st.Seats[4].Hands
	for range 3 {
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	if got := keptFiles(s); len(got) != 2 {
		t.Fatalf("one chair still sits it: kept %v", got)
	}
	if st.Seats[4].Name != "Mine v3 2" || st.Seats[4].Fault != "" || st.Seats[4].Hands <= hands {
		t.Fatalf("the chair still sitting it did not play on: %+v", st.Seats[4])
	}
	// The table's end lets go of the last.
	if st.Snapshot == nil {
		t.Fatal("no snapshot to name the table's copy")
	}
	if c := call(t, ts, "POST", "/api/drop", map[string]any{"table": st.Table, "copy": st.Snapshot.Copy, "owner": owner}, nil); c != 200 {
		t.Fatalf("drop: %d", c)
	}
	for end := time.Now().Add(10 * time.Second); len(keptFiles(s)) != 0; time.Sleep(10 * time.Millisecond) {
		if time.Now().After(end) { // the drop closes the table apart from its answer
			t.Fatalf("the table dropped: kept %v", keptFiles(s))
		}
	}
}

// Two servers given the same -work keep their files in folders of their
// own inside it: when one lets go of a version, the other, still seating
// it, keeps its files and plays on with its data.
func TestTwoServersOnOneWorkKeepTheirOwnFiles(t *testing.T) {
	parent := t.TempDir()
	f := serveFiles(t)
	v := versionOf(t, f, "Mine v3", "mine3", guest(t, "../../guests/tgen"), "../../guests/tgen/animals/badger")
	owner := "github:1"
	var ss []*server
	var tss []*httptest.Server
	var sts []state
	for range 2 {
		s, ts, _ := versionServer(t)
		dir, err := workDir(parent)
		if err != nil {
			t.Fatal(err)
		}
		s.versions.Work = dir
		st := openPlay(t, ts, owner)
		if st, _ = toVersion(t, ts, st, owner, 2, v); st.Seats[2].Loading != "Mine v3" {
			t.Fatalf("chair 2 to the version: %+v", st.Seats[2])
		}
		loaded(t, s)
		ss, tss, sts = append(ss, s), append(tss, ts), append(sts, toSitting(t, ts, st, owner, 2, "Mine v3"))
	}
	if ss[0].versions.Work == ss[1].versions.Work {
		t.Fatalf("both servers keep their files in %s", ss[0].versions.Work)
	}
	a, b := sts[0], sts[1]
	a = chairTo(t, tss[0], a, owner, 2, "bot")
	for a.Seats[2].Name == "Mine v3" {
		a = toOwnersTurn(t, tss[0], playOn(t, tss[0], a, owner), owner, 0)
	}
	if got := keptFiles(ss[0]); len(got) != 0 {
		t.Fatalf("the server that let go keeps %v", got)
	}
	hands := b.Seats[2].Hands
	for range 3 {
		b = toOwnersTurn(t, tss[1], playOn(t, tss[1], b, owner), owner, 0)
	}
	if got := keptFiles(ss[1]); len(got) != 2 || b.Seats[2].Name != "Mine v3" || b.Seats[2].Fault != "" || b.Seats[2].Hands <= hands {
		t.Fatalf("the other server: kept %v, chair 2 %+v", got, b.Seats[2])
	}
}

// A server keeps versions' files in a folder of its own inside -work, made
// as it starts.
func TestAServerMakesItsOwnFolderInWork(t *testing.T) {
	wasm := guest(t, seatsGuest)
	dir := t.TempDir()
	bin, mod, parent := filepath.Join(dir, "ringtable"), filepath.Join(dir, "seats.wasm"), filepath.Join(dir, "work")
	if err := os.WriteFile(mod, wasm, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(parent, 0o755); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("go", "build", "-o", bin, ".").CombinedOutput(); err != nil {
		t.Fatalf("build: %v\n%s", err, out)
	}
	cmd := exec.Command(bin, "-addr", "127.0.0.1:0", "-work", parent, "-bot", "Seats="+mod)
	errs, err := cmd.StderrPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { cmd.Process.Kill(); cmd.Wait() }()
	serving := make(chan bool, 1)
	go func() {
		sc := bufio.NewScanner(errs)
		for sc.Scan() {
			if strings.Contains(sc.Text(), "serving on") {
				serving <- true
			}
		}
	}()
	select {
	case <-serving:
	case <-time.After(time.Minute):
		t.Fatal("the server never said it was serving")
	}
	if es, _ := os.ReadDir(parent); len(es) != 1 || !strings.HasPrefix(es[0].Name(), "ringtable-") {
		t.Fatalf("serving, -work holds %v: want its one folder", es)
	}
}

// A chair given away while its version is still coming down lets go of
// the version once its load has ended, not before: the load still uses
// its files.
func TestAVersionGivenAwayAsItLoadsIsLetGoWhenItsLoadEnds(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v3", "mine3", guest(t, "../../guests/tgen"), "../../guests/tgen/animals/badger")
	f.gate = make(chan struct{})
	st, code := toVersion(t, ts, st, owner, 2, v)
	if code != 200 {
		t.Fatalf("chair 2 to the version: %d", code)
	}
	st = chairTo(t, ts, st, owner, 2, "bot")
	s.kept.mu.Lock()
	held := s.kept.modules[v.Module]
	s.kept.mu.Unlock()
	if held != 1 {
		t.Fatalf("given away as it loads: %d seats hold its module, want its load's 1", held)
	}
	f.open()
	loaded(t, s)
	if got := keptFiles(s); len(got) != 0 {
		t.Fatalf("its load ended: kept %v", got)
	}
}

// A table restored after its version was let go of (its table had been
// dropped here) brings the version down again and seats it.
func TestARestoreAfterAVersionWasLetGoLoadsItAgain(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v2", "m2", guest(t, seatsGuest), "")
	if _, code := toVersion(t, ts, st, owner, 1, v); code != 200 {
		t.Fatalf("chair 1 to the version: %d", code)
	}
	loaded(t, s)
	st = toSitting(t, ts, st, owner, 1, "Mine v2")
	sn := st.Snapshot
	if c := call(t, ts, "POST", "/api/drop", map[string]any{"table": st.Table, "copy": sn.Copy, "owner": owner}, nil); c != 200 {
		t.Fatalf("drop: %d", c)
	}
	for end := time.Now().Add(10 * time.Second); len(keptFiles(s)) != 0; time.Sleep(10 * time.Millisecond) {
		if time.Now().After(end) {
			t.Fatalf("the table dropped: kept %v", keptFiles(s))
		}
	}
	again := versionOf(t, f, "Mine v2", "m2-again", guest(t, seatsGuest), "")
	var back state
	if c := call(t, ts, "POST", "/api/restore", map[string]any{"snapshot": sn, "versions": []version{again}}, &back); c != 200 {
		t.Fatalf("restore: %d", c)
	}
	loaded(t, s)
	back = toSitting(t, ts, back, owner, 1, "Mine v2")
	if back.Seats[1].Fault != "" || f.got["/bots/m2-again.wasm"] != 1 || len(keptFiles(s)) != 1 {
		t.Fatalf("restored: chair 1 %+v, came down %d times, kept %v", back.Seats[1], f.got["/bots/m2-again.wasm"], keptFiles(s))
	}
}

// playOn folds or checks the owner's move.
func playOn(t *testing.T, ts *httptest.Server, st state, owner string) state {
	t.Helper()
	m := map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand, "step": st.Step, "kind": "fold"}
	if st.Legal.Check {
		m["kind"] = "check"
	}
	var got state
	if c := call(t, ts, "POST", "/api/act", m, &got); c != 200 {
		t.Fatalf("act: %d", c)
	}
	return got
}

// A version whose files are not its shas, can't come down, or whose bot
// won't start, stops as it loads: a bot from the pool takes its chair at
// the next hand, the seat shows why it stood up, and the log says so; its
// module is never compiled when it is not its sha.
func TestAVersionThatDoesNotLoadGivesAPoolBotItsChair(t *testing.T) {
	seats, ctorerr := guest(t, seatsGuest), guest(t, "../../testdata/guests/ctorerr")
	for _, c := range []struct {
		name string
		v    func(f *files) version
		why  string
	}{
		{"wrong sha", func(f *files) version {
			v := versionOf(t, f, "Mine v1", "a", seats, "")
			v.Module = session.ModuleSHA(ctorerr)
			return v
		}, "came down as module"},
		{"gone", func(f *files) version {
			v := versionOf(t, f, "Mine v1", "b", seats, "")
			v.Files.Module = strings.Replace(v.Files.Module, "sig=secret", "sig=old", 1)
			return v
		}, "status 404"},
		{"won't start", func(f *files) version { return versionOf(t, f, "Mine v1", "c", ctorerr, "") }, "start"},
	} {
		t.Run(c.name, func(t *testing.T) {
			f := serveFiles(t)
			s, ts, logged := versionServer(t)
			owner := "github:1"
			st := openPlay(t, ts, owner)
			if _, code := toVersion(t, ts, st, owner, 3, c.v(f)); code != 200 {
				t.Fatalf("chair to version: %d", code)
			}
			loaded(t, s)
			before := st.Seats[3].Name
			st = toOwnersTurn(t, ts, st, owner, 0)
			if n := st.Seats[3].Name; n == before || n == "Mine v1" || !strings.HasPrefix(n, "Random") && !strings.HasPrefix(n, "Caller") {
				t.Fatalf("chair 3 at the next hand, after %s: %+v", before, st.Seats[3])
			}
			tb := s.tables[st.Table]
			tb.mu.Lock()
			var fault string
			for _, e := range tb.t.Result().Entries {
				if e.Player.(*player).name == "Mine v1" && e.Fault != nil {
					fault = e.Fault.String()
				}
			}
			tb.mu.Unlock()
			if !strings.Contains(fault, c.why) {
				t.Fatalf("the version's entry: fault %q, want %q", fault, c.why)
			}
			if strings.Contains(fault, "secret") || strings.Contains(logged.String(), "secret") {
				t.Fatal("a signed URL's signature was shown")
			}
			if strings.Contains(fault, "/bots/") || strings.Contains(logged.String(), "/bots/") {
				t.Fatalf("a file's path was shown: %s", fault)
			}
			if lines := logLines(t, logged, "version did not load"); len(lines) != 1 || !strings.Contains(fmt.Sprint(lines[0]), c.why) {
				t.Fatalf("logged %v", lines)
			}
			if _, err := os.Stat(filepath.Join(s.versions.Work, "modules", session.ModuleSHA(ctorerr)+".wasm")); c.name == "wrong sha" && err == nil {
				t.Fatal("a module that is not its sha was kept")
			}
		})
	}
}

// A version is refused as it is given when it was never measured, has no
// name, or no files: nothing changes at the table.
func TestAVersionNotFitToSitIsRefused(t *testing.T) {
	f := serveFiles(t)
	_, ts, _ := versionServer(t)
	owner := "github:1"
	st := openPlay(t, ts, owner)
	good := version{Name: "Mine v1", Module: strings.Repeat("ab", 32), Peak: 1 << 20, Files: &versionFiles{Module: f.put("/m", []byte("x"))}}
	for name, v := range map[string]version{
		"unmeasured": {Name: good.Name, Module: good.Module, Files: good.Files},
		"no name":    {Module: good.Module, Peak: good.Peak, Files: good.Files},
		"no files":   {Name: good.Name, Module: good.Module, Peak: good.Peak},
		"no data":    {Name: good.Name, Module: good.Module, Data: strings.Repeat("cd", 32), Peak: good.Peak, Files: good.Files},
	} {
		if got, code := toVersion(t, ts, st, owner, 1, v); code != 400 {
			t.Fatalf("%s: %d %+v", name, code, got.Seats)
		}
	}
	var after state
	call(t, ts, "GET", "/api/state?owner="+owner+"&table="+st.Table, nil, &after)
	if after.Seats[1].Loading != "" {
		t.Fatalf("a refused version is loading: %+v", after.Seats[1])
	}
	// to version without one, or a version with another to
	m := map[string]any{"table": st.Table, "owner": owner, "chair": 1, "to": "version"}
	if c := call(t, ts, "POST", "/api/chair", m, nil); c != 400 {
		t.Fatalf("to version with none: %d", c)
	}
	m["to"], m["version"] = "bot", good
	if c := call(t, ts, "POST", "/api/chair", m, nil); c != 400 {
		t.Fatalf("a version with to bot: %d", c)
	}
}

// A table saved with a version in a chair comes back on another server
// at once, the chair loading, with fresh URLs for its files: no hand is
// played on until it has loaded, and then the table plays on from the
// decision it was saved at. A restore that does not say where a seated
// version's files are, or gives one it does not seat, is refused.
func TestRestoreLoadsItsVersions(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	s.snapshots = true
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v2", "m2", guest(t, seatsGuest), "")
	toVersion(t, ts, st, owner, 1, v)
	loaded(t, s)
	st = toOwnersTurn(t, ts, st, owner, 0)
	for st.Seats[1].Name != "Mine v2" || st.ToAct != 0 || st.Over {
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	sn := st.Snapshot
	b, _ := json.Marshal(sn)
	if bytes.Contains(b, []byte("secret")) || bytes.Contains(b, []byte("/bots/")) {
		t.Fatalf("a snapshot holds a version's URLs: %s", b)
	}
	f2 := serveFiles(t)
	s2, ts2, _ := versionServer(t)
	s2.snapshots = true
	again := versionOf(t, f2, "Mine v2", "m2-again", guest(t, seatsGuest), "")
	other := versionOf(t, f2, "Other v1", "o1", guest(t, seatsGuest), "")
	for name, vs := range map[string][]version{"none": nil, "extra": {again, other}, "no files": {{Name: again.Name, Module: again.Module, Peak: again.Peak}}} {
		if c := call(t, ts2, "POST", "/api/restore", map[string]any{"snapshot": sn, "versions": vs}, nil); c != 400 {
			t.Fatalf("restore, versions %s: %d", name, c)
		}
	}
	f2.gate = make(chan struct{})
	var back state
	if c := call(t, ts2, "POST", "/api/restore", map[string]any{"snapshot": sn, "versions": []version{again}}, &back); c != 200 {
		t.Fatalf("restore: %d", c)
	}
	if back.Seats[1].Loading != "Mine v2" || back.ToAct != 0 || back.Hand != st.Hand {
		t.Fatalf("restored: hand %d to act %d, chair 1 %+v", back.Hand, back.ToAct, back.Seats[1])
	}
	// The owner's move is taken, and the table waits there for the
	// version: no bot moves after it. A seat change mid-hand moves
	// nothing either.
	step := back.Step
	back = playOn(t, ts2, back, owner)
	if back.Over || back.Step != step+1 || back.Seats[1].Loading != "Mine v2" {
		t.Fatalf("act played on past a version loading: over %v, step %d after %d, %+v", back.Over, back.Step, step, back.Seats[1])
	}
	back = chairTo(t, ts2, back, owner, 3, "bot")
	if back.Over || back.Step != step+1 {
		t.Fatalf("chair played on past a version loading: over %v, step %d", back.Over, back.Step)
	}
	waiting := back
	var held state
	if c := call(t, ts2, "POST", "/api/next", map[string]any{"table": back.Table, "owner": owner, "hand": back.Hand}, &held); c != 200 || held.Step != waiting.Step || held.Hand != waiting.Hand {
		t.Fatalf("next while the version loads: %d, step %d (was %d)", c, held.Step, waiting.Step)
	}
	f2.open()
	loaded(t, s2)
	// Once it has loaded, next plays on from the decision it waited at.
	if c := call(t, ts2, "POST", "/api/next", map[string]any{"table": back.Table, "owner": owner, "hand": back.Hand}, fresh(&st)); c != 200 || st.Hand == held.Hand && st.Step == held.Step {
		t.Fatalf("next once loaded: %d, hand %d step %d", c, st.Hand, st.Step)
	}
	st = toOwnersTurn(t, ts2, st, owner, 0)
	if st.Seats[1].Name != "Mine v2" || st.Seats[1].Loading != "" || st.Seats[1].Fault != "" {
		t.Fatalf("after loading: %+v", st.Seats[1])
	}
}

// With -snapshots, a server holding -tables tables refuses another busy
// (503, {"busy": true}) rather than close one in use; an owner's new
// table, which replaces theirs, is let in. With -memory, a table, a
// restore or a version whose seats' memory would pass it is refused busy,
// and a table that closes gives its memory back.
func TestBusy(t *testing.T) {
	answer := func(ts *httptest.Server, path string, in any) (int, map[string]any) {
		var body bytes.Buffer
		json.NewEncoder(&body).Encode(in)
		res, err := http.Post(ts.URL+path, "application/json", &body)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		var m map[string]any
		json.NewDecoder(res.Body).Decode(&m)
		return res.StatusCode, m
	}
	s, ts, _ := versionServer(t)
	s.snapshots, s.maxTables = true, 2
	openPlay(t, ts, "github:1")
	openPlay(t, ts, "github:2")
	if c, m := answer(ts, "/api/new", map[string]any{"play": true, "owner": "github:3"}); c != 503 || m["busy"] != true {
		t.Fatalf("a third table at -tables 2: %d %v", c, m)
	}
	if c, _ := answer(ts, "/api/new", map[string]any{"play": true, "owner": "github:2"}); c != 200 {
		t.Fatalf("an owner's new table, replacing theirs: %d", c)
	}
	if len(s.tables) != 2 || s.opening != 0 {
		t.Fatalf("%d tables, %d opening", len(s.tables), s.opening)
	}

	// Memory: the pool's bots are limited to 100 MiB a seat, and a table
	// holds a spare of 100 MiB besides its five bots: room for two tables.
	s, ts, _ = versionServer(t)
	s.snapshots = true
	for i := range s.pool {
		s.pool[i].reserve = 100 << 20
	}
	s.mem = &budget{limit: 1200 << 20}
	a := openPlay(t, ts, "github:1")
	openPlay(t, ts, "github:2")
	if s.mem.used.Load() != 1200<<20 {
		t.Fatalf("two tables hold %d MiB", s.mem.used.Load()>>20)
	}
	if c, m := answer(ts, "/api/new", map[string]any{"play": true, "owner": "github:3"}); c != 503 || m["busy"] != true {
		t.Fatalf("a table past -memory: %d %v", c, m)
	}
	if s.mem.used.Load() != 1200<<20 || s.opening != 0 {
		t.Fatalf("a refused table: %d MiB held, opening %d", s.mem.used.Load()>>20, s.opening)
	}
	// A bot from the pool given a chair waits beside the one sitting there,
	// both live: it needs its own room.
	if c, m := answer(ts, "/api/chair", map[string]any{"table": a.Table, "owner": "github:1", "chair": 2, "to": "bot:Caller"}); c != 503 || m["busy"] != true {
		t.Fatalf("a pool bot queued past -memory: %d %v", c, m)
	}
	f := serveFiles(t)
	v := versionOf(t, f, "Mine v1", "m1", []byte("not a module"), "") // limited to 256 MiB, all of it held while it waits beside the sitter
	if c, m := answer(ts, "/api/chair", map[string]any{"table": a.Table, "owner": "github:1", "chair": 1, "to": "version", "version": v}); c != 503 || m["busy"] != true {
		t.Fatalf("a version past -memory: %d %v", c, m)
	}
	s.mu.Lock()
	tb := s.tables[s.mine["github:2"]]
	s.drop(tb)
	s.mu.Unlock()
	evict(tb)
	if s.mem.used.Load() != 600<<20 {
		t.Fatalf("after a table closed, %d MiB held", s.mem.used.Load()>>20)
	}
	if c, _ := answer(ts, "/api/chair", map[string]any{"table": a.Table, "owner": "github:1", "chair": 1, "to": "version", "version": v}); c != 200 {
		t.Fatalf("a version with room: %d", c)
	}
	loaded(t, s)
	if s.mem.used.Load() != 856<<20 {
		t.Fatalf("a version that did not load, not yet stood up: %d MiB held", s.mem.used.Load()>>20)
	}
}

// heldMiB is what the server's seats hold, in MiB.
func heldMiB(s *server) uint64 { return s.mem.used.Load() >> 20 }

// A pool bot takes the chair of a version that did not load even when the
// server is full and needs more than the version gave back: its limit
// comes from the table's spare, which it gives back as it closes; without
// the spare free, it would be refused for want of room.
func TestAReplacementTakesTheSpareWhenTheServerIsFull(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	s.snapshots = true
	for i := range s.pool {
		s.pool[i].reserve = 512 << 20
	}
	v := versionOf(t, f, "Mine v1", "bad", guest(t, "../../testdata/guests/ctorerr"), "") // limited to 256 MiB
	owner := "github:1"
	s.mem = &budget{limit: 512<<20 + 5*512<<20 + 256<<20} // the spare, five bots and the version: full
	st := openPlay(t, ts, owner)
	if heldMiB(s) != 3072 {
		t.Fatalf("a new table holds %d MiB (want its spare and five bots)", heldMiB(s))
	}
	if _, code := toVersion(t, ts, st, owner, 0, v); code != 200 { // the owner's chair: they stand up
		t.Fatalf("chair to version: %d", code)
	}
	if heldMiB(s) != 3328 {
		t.Fatalf("held %d MiB with the version loading", heldMiB(s))
	}
	loaded(t, s)
	for range 4 {
		var got state
		if c := call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, &got); c != 200 {
			t.Fatalf("next: %d", c)
		}
		st = got
	}
	if n := st.Seats[0].Name; n == "Mine v1" || n == "" || st.Seats[0].Loading != "" || st.Done {
		t.Fatalf("chair 0 after the version stood up: %+v, done %v", st.Seats[0], st.Done)
	}
	s.mu.Lock()
	tb := s.tables[st.Table]
	s.mu.Unlock()
	if heldMiB(s) != 3072 || tb.spare.used.Load() != 512<<20 {
		t.Fatalf("after the version's sandbox went: %d MiB held, %d MiB of the spare", heldMiB(s), tb.spare.used.Load()>>20)
	}
	s.mu.Lock()
	s.drop(tb)
	s.mu.Unlock()
	evict(tb)
	if heldMiB(s) != 0 {
		t.Fatalf("after the table closed, %d MiB held", heldMiB(s))
	}
}

// A restored table's version, sitting in its chair and still loading,
// whose chair is given to a bot between hands: the deal does not wait for
// the version, and the bot sits; the version's load may still start a
// sandbox of its whole limit, so both are held until the load ends.
func TestAChairGivenAwayFromASeatedLoadHoldsBoth(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	s.snapshots = true
	for i := range s.pool {
		s.pool[i].reserve = 100 << 20
	}
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v1", "m", guest(t, seatsGuest), "")
	toVersion(t, ts, st, owner, 1, v)
	loaded(t, s)
	st = toOwnersTurn(t, ts, st, owner, 0)
	for st.Seats[1].Name != "Mine v1" {
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	for k := 0; !st.Over; k++ {
		if k > 30 {
			t.Fatal("the hand never ended")
		}
		st = playOn(t, ts, st, owner)
	}
	f2 := serveFiles(t)
	s2, ts2, _ := versionServer(t)
	s2.snapshots = true
	for i := range s2.pool {
		s2.pool[i].reserve = 100 << 20
	}
	s2.mem = &budget{limit: 1 << 40}
	f2.gate = make(chan struct{})
	again := versionOf(t, f2, "Mine v1", "m-again", guest(t, seatsGuest), "")
	var rs state
	if c := call(t, ts2, "POST", "/api/restore", map[string]any{"snapshot": st.Snapshot, "versions": []version{again}}, &rs); c != 200 {
		t.Fatalf("restore: %d", c)
	}
	if heldMiB(s2) != 756 { // the spare, four bots and the version
		t.Fatalf("restored: %d MiB held", heldMiB(s2))
	}
	rs = chairTo(t, ts2, rs, owner, 1, "bot")
	rs = toOwnersTurn(t, ts2, rs, owner, 0)
	if rs.Seats[1].Name == "Mine v1" || heldMiB(s2) != 856 {
		t.Fatalf("dealt on: chair 1 %q, %d MiB held (want the bot's and the loading version's both)", rs.Seats[1].Name, heldMiB(s2))
	}
	f2.open()
	loaded(t, s2)
	if heldMiB(s2) != 600 {
		t.Fatalf("after the load: %d MiB held", heldMiB(s2))
	}
}

// A version given away while it still loads keeps its memory until its
// load has finished and closed what it made: a chair given meanwhile is
// refused if it would need that memory, and the memory comes back after.
func TestALoadGivenAwayHoldsItsMemoryUntilItEnds(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	s.snapshots = true
	for i := range s.pool {
		s.pool[i].reserve = 100 << 20
	}
	s.mem = &budget{limit: 600<<20 + 256<<20 + 100<<20}
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v1", "slow", guest(t, seatsGuest), "")
	f.gate = make(chan struct{})
	if _, code := toVersion(t, ts, st, owner, 2, v); code != 200 {
		t.Fatalf("chair to version: %d", code)
	}
	chairTo(t, ts, st, owner, 2, "bot") // given away while its files are still coming down
	if heldMiB(s) != 956 {              // the bot queued for its chair holds its own 100
		t.Fatalf("a load given away: %d MiB held, want its memory still held", heldMiB(s))
	}
	again := versionOf(t, f, "Mine v2", "slow2", guest(t, seatsGuest), "")
	if _, code := toVersion(t, ts, st, owner, 3, again); code != 503 {
		t.Fatalf("another version while the first load holds the memory: %d", code)
	}
	f.open()
	loaded(t, s)
	if heldMiB(s) != 700 {
		t.Fatalf("after the load ended, %d MiB held (want the chairs and the queued bot)", heldMiB(s))
	}
	st = toOwnersTurn(t, ts, st, owner, 0) // the queued bot sits, and the one it replaced closes
	if heldMiB(s) != 600 {
		t.Fatalf("after the queued bot sat, %d MiB held", heldMiB(s))
	}
}

// A file comes from https, or http to this machine; an error names the
// URL without its query (its signature); a file past the limit is refused.
func TestURLSource(t *testing.T) {
	f := serveFiles(t)
	src := newURLSource(5)
	if err := src.Fetch(context.Background(), f.put("/ok", []byte("hello")), filepath.Join(t.TempDir(), "plain")); err == nil || !strings.Contains(err.Error(), "an https URL") {
		t.Fatalf("http to this machine, not local: %v", err)
	}
	src.local = true
	dir := t.TempDir()
	closed := httptest.NewServer(http.NotFoundHandler())
	closed.Close() // a place that does not answer: the client's own error, which names its URL
	for name, c := range map[string]struct{ from, want string }{
		"no answer": {closed.URL + "/x?sig=secret", "GET " + closed.URL + ": no answer"},
		"moved":     {f.ts.URL + "/moved?sig=secret", "status 302"},
		"elsewhere": {"http://192.0.2.1/x?sig=secret", "an https URL"},
		"not found": {f.ts.URL + "/none?sig=secret", "status 404"},
		"no url":    {"::", "not a URL"},
	} {
		err := src.Fetch(context.Background(), c.from, filepath.Join(dir, name))
		if err == nil || !strings.Contains(err.Error(), c.want) || strings.Contains(err.Error(), "secret") {
			t.Fatalf("%s: %v", name, err)
		}
	}
	at := f.put("/ok", []byte("hello"))
	if err := src.Fetch(context.Background(), at, filepath.Join(dir, "ok")); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(filepath.Join(dir, "ok")); string(b) != "hello" {
		t.Fatalf("%q", b)
	}
	// A transport that fails quoting the whole URL, signature and all, as
	// some do: none of its text is told.
	quoting := newURLSource(5)
	quoting.local = true
	quoting.client.Transport = roundTrip(func(r *http.Request) (*http.Response, error) {
		return nil, fmt.Errorf("proxy refused %s", r.URL.String())
	})
	if err := quoting.Fetch(context.Background(), at, filepath.Join(dir, "quoted")); err == nil || strings.Contains(err.Error(), "secret") || strings.Contains(err.Error(), "proxy") {
		t.Fatalf("a failing transport: %v", err)
	}
	// An upstream answer whose status text quotes the URL: only its code is told.
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/plain")
		w.WriteHeader(http.StatusForbidden)
		fmt.Fprintf(w, "signature mismatch for %s", r.URL.String())
	}))
	defer upstream.Close()
	if err := src.Fetch(context.Background(), upstream.URL+"/x?sig=secret", filepath.Join(dir, "up")); err == nil || err.Error() != "GET "+upstream.URL+": status 403" {
		t.Fatalf("an upstream refusal: %v", err)
	}
	big := f.put("/big", []byte("hello!"))
	if err := src.Fetch(context.Background(), big, filepath.Join(dir, "big")); err == nil || !strings.Contains(err.Error(), "more than 5 bytes") {
		t.Fatalf("a file past the limit: %v", err)
	}
}

// roundTrip is an http.RoundTripper made of a function.
type roundTrip func(*http.Request) (*http.Response, error)

func (f roundTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

// A table restored with a version sitting in a chair, still loading, and
// closed before the load ends: the version's memory stays held (its load
// may still start a sandbox) until the load ends.
func TestATableClosedWhileItsVersionLoadsHoldsItsMemory(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	s.snapshots = true
	for i := range s.pool {
		s.pool[i].reserve = 100 << 20
	}
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v1", "m", guest(t, seatsGuest), "")
	toVersion(t, ts, st, owner, 1, v)
	loaded(t, s)
	st = toOwnersTurn(t, ts, st, owner, 0)
	for st.Seats[1].Name != "Mine v1" {
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	f2 := serveFiles(t)
	s2, ts2, _ := versionServer(t)
	s2.snapshots = true
	for i := range s2.pool {
		s2.pool[i].reserve = 100 << 20
	}
	s2.mem = &budget{limit: 1 << 40}
	f2.gate = make(chan struct{})
	again := versionOf(t, f2, "Mine v1", "m-again", guest(t, seatsGuest), "")
	if c := call(t, ts2, "POST", "/api/restore", map[string]any{"snapshot": st.Snapshot, "versions": []version{again}}, nil); c != 200 {
		t.Fatalf("restore: %d", c)
	}
	if heldMiB(s2) != 756 { // the spare and four bots of 100, and the version's 256
		t.Fatalf("restored: %d MiB held", heldMiB(s2))
	}
	s2.mu.Lock()
	tb := s2.tables[st.Table]
	s2.drop(tb)
	s2.mu.Unlock()
	evict(tb)
	if heldMiB(s2) != 256 {
		t.Fatalf("closed while its version loads: %d MiB held, want the version's 256", heldMiB(s2))
	}
	f2.open()
	loaded(t, s2)
	if heldMiB(s2) != 0 {
		t.Fatalf("after the load ended, %d MiB held", heldMiB(s2))
	}
}

// A restored version still queued for a chair waits beside its sitter,
// both live: each holds its whole limit.
func TestARestoredQueuedVersionHoldsItsWholeLimit(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	s.snapshots = true
	for i := range s.pool {
		s.pool[i].reserve = 100 << 20
	}
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v1", "m", guest(t, seatsGuest), "")
	st, code := toVersion(t, ts, st, owner, 1, v) // chair 1's bot plays on: the version is queued
	if code != 200 {
		t.Fatalf("chair to version: %d", code)
	}
	loaded(t, s)
	f2 := serveFiles(t)
	s2, ts2, _ := versionServer(t)
	s2.snapshots = true
	for i := range s2.pool {
		s2.pool[i].reserve = 100 << 20
	}
	s2.mem = &budget{limit: 1 << 40}
	f2.gate = make(chan struct{})
	again := versionOf(t, f2, "Mine v1", "m-again", guest(t, seatsGuest), "")
	if c := call(t, ts2, "POST", "/api/restore", map[string]any{"snapshot": st.Snapshot, "versions": []version{again}}, nil); c != 200 {
		t.Fatalf("restore: %d", c)
	}
	if heldMiB(s2) != 856 { // the spare and five bots of 100, and the queued version's 256
		t.Fatalf("restored with a version queued: %d MiB held", heldMiB(s2))
	}
	f2.open()
	loaded(t, s2)
}

// A server without -snapshots (the ring inside the web's own container)
// seats no coach's version: an api/chair that gives one, as a page would
// send it with the owner set, is refused before any file is asked for.
func TestAVersionNeedsTheService(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	s.snapshots = false
	owner := "github:1"
	st := openPlay(t, ts, owner)
	v := versionOf(t, f, "Mine v1", "m", guest(t, seatsGuest), "")
	v.Files.Native = f.put("/native", []byte("machine code"))
	var in info
	if code := call(t, ts, "GET", "/api/info", nil, &in); code != 200 || in.Versions {
		t.Fatalf("info without -snapshots: %d, versions %v", code, in.Versions)
	}
	if _, code := toVersion(t, ts, st, owner, 1, v); code != 404 {
		t.Fatalf("a version given to a server without -snapshots: %d", code)
	}
	s.snapshots = true
	if code := call(t, ts, "GET", "/api/info", nil, &in); code != 200 || !in.Versions {
		t.Fatalf("info with -snapshots: %d, versions %v", code, in.Versions)
	}
	s.snapshots = false
	loaded(t, s)
	f.mu.Lock()
	defer f.mu.Unlock()
	for p, n := range f.got {
		if n > 0 {
			t.Fatalf("a refused version's file %s was asked for %d times", p, n)
		}
	}
}

// -local-files is the local stack's: refused in a Cloud Run service
// (K_SERVICE set), and without -snapshots, which alone seats a version.
func TestCheckLocalFiles(t *testing.T) {
	for _, c := range []struct {
		on, snapshots bool
		service, want string
	}{
		{false, false, "obgl-ring", ""},
		{true, true, "", ""},
		{true, true, "obgl-ring", "local stack"},
		{true, false, "", "-snapshots"},
	} {
		err := checkLocalFiles(c.on, c.snapshots, c.service)
		if (c.want == "") != (err == nil) || err != nil && !strings.Contains(err.Error(), c.want) {
			t.Fatalf("%+v: %v", c, err)
		}
	}
}

package sdk

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// fakeLeague is the league's submission API and an upload session store
// that speak the protocols SubmitBot uses, with a fault to inject: the
// first PUT of a chunk past cutAt keeps only half the chunk and drops the
// connection.
type fakeLeague struct {
	t       *testing.T
	mu      sync.Mutex
	have    map[string][]byte // upload sessions by sha256
	known   map[string]bool   // files the account already has
	cutAt   int64
	cut     bool
	down    bool  // after the cut, every PUT is a 503
	got     int64 // body bytes received by PUTs
	sizes   map[string]int64
	started int              // upload sessions
	state   string           // the submission's: open, then checking
	looks   int              // GETs of it while checking: the second answers
	asked   []map[string]any // each submission request's body
	session string           // the finalized submission's session_id, if any
	note    string           // the finalized submission's note, if any
}

func (f *fakeLeague) handler(srv **httptest.Server) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /table/api/bots/submissions", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer obgl_pt_test" {
			http.Error(w, `{"error":"no token"}`, 401)
			return
		}
		var m struct {
			Name string     `json:"name"`
			Wasm FileHash   `json:"wasm"`
			Data []dataFile `json:"data"`
		}
		raw, _ := io.ReadAll(r.Body)
		json.Unmarshal(raw, &m)
		var asked map[string]any
		json.Unmarshal(raw, &asked)
		f.mu.Lock()
		f.asked = append(f.asked, asked)
		f.mu.Unlock()
		var ups []map[string]any
		f.mu.Lock()
		for _, h := range append([]FileHash{m.Wasm}, func() (hs []FileHash) {
			for _, d := range m.Data {
				hs = append(hs, d.FileHash)
			}
			return
		}()...) {
			f.sizes[h.SHA256] = h.Size
			if f.known[h.SHA256] {
				continue
			}
			if _, ok := f.have[h.SHA256]; !ok {
				f.have[h.SHA256] = []byte{}
				f.started++
			}
			ups = append(ups, map[string]any{"sha256": h.SHA256, "size": h.Size, "done": int64(len(f.have[h.SHA256])) == h.Size,
				"session": (*srv).URL + "/s/" + h.SHA256})
		}
		state := f.state
		f.mu.Unlock()
		json.NewEncoder(w).Encode(map[string]any{"id": "s1", "state": state, "uploads": ups})
	})
	mux.HandleFunc("POST /table/api/bots/submissions/s1/finalize", func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		defer f.mu.Unlock()
		f.state = "checking"
		json.NewEncoder(w).Encode(map[string]any{"id": "s1", "state": "checking"})
	})
	mux.HandleFunc("GET /table/api/bots/submissions/s1", func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		defer f.mu.Unlock()
		if f.looks++; f.looks < 2 {
			json.NewEncoder(w).Encode(map[string]any{"id": "s1", "state": "checking"})
			return
		}
		for sha, b := range f.have {
			sum := sha256.Sum256(b)
			if hex.EncodeToString(sum[:]) != sha {
				json.NewEncoder(w).Encode(map[string]any{"id": "s1", "state": "rejected", "problems": []string{"bad bytes for " + sha}})
				return
			}
		}
		done := map[string]any{"id": "s1", "state": "finalized",
			"bot": BotVersion{Name: "mybot", Version: 1, CreatedAt: 1800000000}}
		if f.session != "" {
			done["session_id"], done["session_url"] = f.session, "/sessions/"+f.session
		}
		if f.note != "" {
			done["note"] = f.note
		}
		json.NewEncoder(w).Encode(done)
	})
	rng := regexp.MustCompile(`^bytes (?:(\d+)-(\d+)|\*)/(\d+)$`)
	mux.HandleFunc("PUT /s/{sha}", func(w http.ResponseWriter, r *http.Request) {
		sha := r.PathValue("sha")
		m := rng.FindStringSubmatch(r.Header.Get("Content-Range"))
		f.mu.Lock()
		size := f.sizes[sha]
		f.mu.Unlock()
		if m == nil || m[3] != strconv.FormatInt(size, 10) {
			http.Error(w, "bad range "+r.Header.Get("Content-Range"), 400)
			return
		}
		if r.Header.Get("Authorization") != "" {
			http.Error(w, "a token sent to an upload session", 400)
			return
		}
		body, _ := io.ReadAll(r.Body)
		f.mu.Lock()
		if f.down && f.cut {
			f.mu.Unlock()
			http.Error(w, "down", 503)
			return
		}
		f.got += int64(len(body))
		have := f.have[sha]
		if m[1] != "" {
			first, _ := strconv.ParseInt(m[1], 10, 64)
			if first != int64(len(have)) {
				f.mu.Unlock()
				http.Error(w, "not where the session is", 400)
				return
			}
			if !f.cut && f.cutAt > 0 && first >= f.cutAt {
				f.cut = true
				f.have[sha] = append(have, body[:len(body)/2]...)
				f.mu.Unlock()
				conn, _, _ := w.(http.Hijacker).Hijack()
				conn.Close()
				return
			}
			have = append(have, body...)
			f.have[sha] = have
		}
		f.mu.Unlock()
		if int64(len(have)) == size {
			w.WriteHeader(200)
			return
		}
		if len(have) > 0 {
			w.Header().Set("Range", fmt.Sprintf("bytes=0-%d", len(have)-1))
		}
		w.WriteHeader(308)
	})
	return mux
}

func newFake(t *testing.T) (*fakeLeague, *Table) {
	wait, check := retryWait, checkWait
	retryWait = func(int) time.Duration { return time.Millisecond }
	checkWait = func(int) time.Duration { return time.Millisecond }
	t.Cleanup(func() { retryWait, checkWait = wait, check })
	f := &fakeLeague{t: t, have: map[string][]byte{}, known: map[string]bool{}, sizes: map[string]int64{}, state: "open"}
	var srv *httptest.Server
	srv = httptest.NewServer(f.handler(&srv))
	t.Cleanup(srv.Close)
	return f, &Table{URL: srv.URL + "/table/", Token: "obgl_pt_test"}
}

func writeFile(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestSubmitBotUploadsInChunksAndResumesACutChunk(t *testing.T) {
	f, table := newFake(t)
	dir := t.TempDir()
	big := make([]byte, 3*UploadChunk+12345)
	for i := range big {
		big[i] = byte(i * 7)
	}
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	writeFile(t, filepath.Join(dir, "data", "tables", "big.bin"), big)
	writeFile(t, filepath.Join(dir, "data", "empty.bin"), nil)
	f.cutAt = UploadChunk // the second chunk of big.bin is cut in half
	var log []string
	v, err := table.SubmitBot(context.Background(), SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm"),
		DataDir: filepath.Join(dir, "data"), Log: func(s string) { log = append(log, s) }})
	if err != nil {
		t.Fatalf("%v\n%s", err, strings.Join(log, "\n"))
	}
	if v.Name != "mybot" || v.Version != 1 || !f.cut {
		t.Fatalf("%+v cut=%v", v, f.cut)
	}
	want := int64(len(big) + 8)
	// The cut chunk's first half arrived (counted in got) and was kept; only its second half is sent again.
	if f.got != want+UploadChunk/2 {
		t.Errorf("sent %d body bytes for %d bytes of files: want exactly half a chunk resent (%d)", f.got, want, want+UploadChunk/2)
	}
	if f.started != 3 {
		t.Errorf("%d upload sessions, want 3 (the module, big.bin, the empty file)", f.started)
	}
	if strings.Contains(strings.Join(log, "\n"), "resuming") {
		t.Errorf("a first run resumed:\n%s", strings.Join(log, "\n"))
	}
	if !strings.HasPrefix(log[0], "bot mybot: wasm ") || !strings.Contains(log[0], "data 2 files 25.2 MB") {
		t.Errorf("first line %q: want the sizes first", log[0])
	}
	if !strings.Contains(strings.Join(log, "\n"), "retry 1 after:") {
		t.Errorf("no retry line in\n%s", strings.Join(log, "\n"))
	}
}

func TestSubmitBotRunAgainResumesWhereTheLastRunStopped(t *testing.T) {
	f, table := newFake(t)
	dir := t.TempDir()
	big := make([]byte, 2*UploadChunk+1)
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	writeFile(t, filepath.Join(dir, "data", "big.bin"), big)
	f.cutAt, f.down = UploadChunk, true
	opt := SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm"), DataDir: filepath.Join(dir, "data")}
	_, err := table.SubmitBot(context.Background(), opt)
	if err == nil || !strings.Contains(err.Error(), "run the same submit again to resume") {
		t.Fatalf("%v", err)
	}
	f.down = false
	var log []string
	opt.Log = func(s string) { log = append(log, s) }
	if _, err := table.SubmitBot(context.Background(), opt); err != nil {
		t.Fatal(err)
	}
	if want := int64(len(big)+8) + UploadChunk/2; f.got != want {
		t.Errorf("sent %d body bytes, want %d: the file and half a chunk again", f.got, want)
	}
	if !strings.Contains(strings.Join(log, "\n"), "  resuming at 12.6 MB") {
		t.Errorf("no resume line in\n%s", strings.Join(log, "\n"))
	}
}

func TestSubmitBotSendsOnlyWhatTheLeagueLacks(t *testing.T) {
	f, table := newFake(t)
	dir := t.TempDir()
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	writeFile(t, filepath.Join(dir, "data", "d.bin"), []byte("the data"))
	sum := sha256.Sum256([]byte("the data"))
	f.known[hex.EncodeToString(sum[:])] = true
	if _, err := table.SubmitBot(context.Background(), SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm"), DataDir: filepath.Join(dir, "data")}); err != nil {
		t.Fatal(err)
	}
	if f.got != 8 || f.started != 1 {
		t.Errorf("sent %d bytes in %d sessions: want only the module's 8 in 1", f.got, f.started)
	}
}

func TestSubmitBotRefusesDataTheLeagueWouldNot(t *testing.T) {
	_, table := newFake(t)
	dir := t.TempDir()
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	writeFile(t, filepath.Join(dir, "data", "ok.bin"), []byte("x"))
	writeFile(t, filepath.Join(dir, "data", "sub", ".DS_Store"), []byte("x"))
	_, err := table.SubmitBot(context.Background(), SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm"), DataDir: filepath.Join(dir, "data")})
	if err == nil || !strings.Contains(err.Error(), "sub/.DS_Store: the league does not take hidden files") {
		t.Fatalf("%v", err)
	}
	os.Remove(filepath.Join(dir, "data", "sub", ".DS_Store"))
	if err := os.Symlink("ok.bin", filepath.Join(dir, "data", "link.bin")); err != nil {
		t.Fatal(err)
	}
	_, err = table.SubmitBot(context.Background(), SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm"), DataDir: filepath.Join(dir, "data")})
	if err == nil || !strings.Contains(err.Error(), "link.bin is not a regular file") {
		t.Fatalf("%v", err)
	}
	table.Token = "wrong"
	os.Remove(filepath.Join(dir, "data", "link.bin"))
	_, err = table.SubmitBot(context.Background(), SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm")})
	if err == nil || !strings.Contains(err.Error(), "401") {
		t.Fatalf("%v", err)
	}
}

// A finalized submission's session id says only which session was filed
// with the version: its start may since have failed and its price been
// refunded. So submit names it and links its report, and claims no state.
func TestSubmitBotSaysOnlyWhichSessionItsVersionHas(t *testing.T) {
	f, table := newFake(t)
	f.session = "s-1"
	dir := t.TempDir()
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	var log []string
	opt := SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm"), Log: func(s string) { log = append(log, s) }}
	if _, err := table.SubmitBot(context.Background(), opt); err != nil {
		t.Fatal(err)
	}
	var said string
	for _, l := range log {
		if strings.HasPrefix(l, "session ") {
			said = l
		}
	}
	if !strings.Contains(said, "session s-1") || !strings.HasSuffix(said, table.page("/sessions/s-1")) ||
		strings.Contains(said, "queued") || strings.Contains(said, "paid") {
		t.Errorf("said %q", said)
	}
}

func TestSubmitBotWaitsForTheCheckAndSaysWhatItAnswered(t *testing.T) {
	f, table := newFake(t)
	f.session = "ses1"
	dir := t.TempDir()
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	var log []string
	opt := SubmitOptions{Name: "mybot", Semver: "1.0.0", Division: "beginner", Wasm: filepath.Join(dir, "bot.wasm"), Log: func(s string) { log = append(log, s) }}
	v, err := table.SubmitBot(context.Background(), opt)
	if err != nil || v.Version != 1 || f.looks != 2 {
		t.Fatalf("%+v %v after %d looks", v, err, f.looks)
	}
	text := strings.Join(log, "\n")
	for _, want := range []string{"checking: the league reads every file back and checks the module", "accepted in ",
		"session ses1, filed with this version"} {
		if !strings.Contains(text, want) {
			t.Errorf("no %q in\n%s", want, text)
		}
	}
	// Run again while the league checks it: no upload, no finalize; it waits.
	f.looks, f.got, log = 0, 0, nil
	if v, err := table.SubmitBot(context.Background(), opt); err != nil || v.Version != 1 || f.got != 0 {
		t.Fatalf("%+v %v, %d bytes sent", v, err, f.got)
	}
	if !strings.Contains(strings.Join(log, "\n"), "uploaded before; the league is checking it") {
		t.Errorf("%s", strings.Join(log, "\n"))
	}
	// Waiting is bounded: past CheckFor it says how to look later.
	f.looks = 0
	defer func(d time.Duration) { CheckFor = d }(CheckFor)
	CheckFor = 0
	if _, err := table.SubmitBot(context.Background(), opt); err == nil || err.Error() != "Still checking. See where it stands with: go run ./sdk/cmd/bot status s1" {
		t.Fatalf("%v", err)
	}
	if s, err := table.Submission(context.Background(), "s1"); err != nil || s.State != "checking" {
		t.Fatalf("%+v %v", s, err)
	}
	CheckFor = time.Minute
	// A refusal is the error, in the league's words.
	f.state, f.looks = "open", 0
	f.have[hex.EncodeToString(func() []byte { s := sha256.Sum256([]byte("\x00asm\x01\x00\x00\x00")); return s[:] }())] = []byte("changed")
	f.known = map[string]bool{}
	if _, err := table.SubmitBot(context.Background(), opt); err == nil || !strings.Contains(err.Error(), "the league refused the submission: bad bytes for ") ||
		strings.Contains(err.Error(), "hour") {
		t.Fatalf("%v", err)
	}
}

func TestRangeEnd(t *testing.T) {
	for h, want := range map[string]int64{"": 0, "bytes=0-0": 1, "bytes=0-8388607": 8 << 20} {
		if got, err := rangeEnd(h); err != nil || got != want {
			t.Errorf("%q: %d, %v", h, got, err)
		}
	}
	for _, h := range []string{"bytes=5-9", "bytes 0-9", "bytes=0-x"} {
		if _, err := rangeEnd(h); err == nil {
			t.Errorf("%q: no error", h)
		}
	}
}

func TestBytes(t *testing.T) {
	for n, want := range map[int64]string{0: "0 B", 999: "999 B", 5_242_880: "5.2 MB", 1 << 30: "1.07 GB", 16 << 30: "17.18 GB"} {
		if got := Bytes(n); got != want {
			t.Errorf("%d: %q, want %q", n, got, want)
		}
	}
}

func TestSubmitBotAsksForItsTrack(t *testing.T) {
	f, table := newFake(t)
	dir := t.TempDir()
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	wasm := filepath.Join(dir, "bot.wasm")
	for _, division := range []string{"beginner", "league"} {
		f.mu.Lock()
		f.state, f.looks = "open", 0
		f.mu.Unlock()
		if _, err := table.SubmitBot(context.Background(), SubmitOptions{Name: "mybot", Semver: "1.0.0", Wasm: wasm, Division: division}); err != nil {
			t.Fatal(err)
		}
	}
	if f.asked[0]["division"] != "beginner" || f.asked[1]["division"] != "league" {
		t.Errorf("asked %v", f.asked)
	}
	// None, one the league has not, or practice (not open): refused here, before anything is sent.
	for _, division := range []string{"", "lightweight", "practice"} {
		if _, err := table.SubmitBot(context.Background(), SubmitOptions{Name: "mybot", Semver: "1.0.0", Wasm: wasm, Division: division}); err == nil ||
			!strings.Contains(err.Error(), "beginner, league") || len(f.asked) != 2 {
			t.Errorf("%q: %v after %d asks", division, err, len(f.asked))
		}
	}
}

func TestABotVersionSaysItsTrack(t *testing.T) {
	v := BotVersion{Name: "mybot", Version: 2, CreatedAt: 1800000000, Wasm: FileHash{Size: 1 << 20, SHA256: "54917f724b73aa"}}
	for division, want := range map[string]string{"": "Beginner", "beginner": "Beginner", "practice": "Practice Bot", "league": "League Bot"} {
		v.Division = division
		if got := v.String(); !strings.HasSuffix(got, "  "+want) {
			t.Errorf("division %q: %q", division, got)
		}
	}
}

func TestSubmitBotGivesItsSemverAndSaysTheLeaguesNote(t *testing.T) {
	f, table := newFake(t)
	dir := t.TempDir()
	writeFile(t, filepath.Join(dir, "bot.wasm"), []byte("\x00asm\x01\x00\x00\x00"))
	wasm := filepath.Join(dir, "bot.wasm")
	f.note = "its files are those of mybot 1.0.2, so it is filed as 1.0.2"
	var log []string
	opt := SubmitOptions{Name: "mybot", Semver: "1.0.3", Division: "league", Wasm: wasm, Log: func(s string) { log = append(log, s) }}
	if _, err := table.SubmitBot(context.Background(), opt); err != nil {
		t.Fatal(err)
	}
	if f.asked[0]["semver"] != "1.0.3" || !slices.Contains(log, f.note) {
		t.Errorf("asked %v; said %q", f.asked, log)
	}
	// One the league would refuse: refused here, before anything is sent.
	for _, bad := range []string{"", "1.0", "1.0.3.1", "01.0.3", "1.0.3-rc1", "v1.0.3", "1000000.0.0", " 1.0.3"} {
		opt.Semver = bad
		if _, err := table.SubmitBot(context.Background(), opt); err == nil || !strings.Contains(err.Error(), "MAJOR.MINOR.PATCH") {
			t.Errorf("semver %q: %v", bad, err)
		}
	}
	if len(f.asked) != 1 {
		t.Errorf("%d asks", len(f.asked))
	}
}

func TestABotVersionIsNamedByItsSemver(t *testing.T) {
	v := BotVersion{Name: "mybot", Version: 2, Semver: "1.4.0", CreatedAt: 1800000000}
	if v.Named() != "mybot 1.4.0" || !strings.HasPrefix(v.String(), "mybot 1.4.0  ") {
		t.Errorf("%q / %q", v.Named(), v.String())
	}
	v.Semver = "" // one submitted before versions had semvers: the league's number
	if v.Named() != "mybot v2" || !strings.HasPrefix(v.String(), "mybot v2  ") {
		t.Errorf("%q / %q", v.Named(), v.String())
	}
}

func TestStartSessionNamesTheVersionAndItsDivision(t *testing.T) {
	var asked []map[string]any
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var m map[string]any
		json.NewDecoder(r.Body).Decode(&m)
		asked = append(asked, m)
		json.NewEncoder(w).Encode(map[string]any{"session": "s-1", "state": "queued", "tables": 4, "url": "/table/sessions/s-1"})
	}))
	defer srv.Close()
	table := &Table{URL: srv.URL + "/table/", Token: "obgl_pt_test"}
	for _, opt := range []SessionOptions{{Bot: "mybot", Division: "league", Version: "1.0.3"}, {Bot: "mybot", Division: "league", Number: 3},
		{Bot: "mybot", Division: "beginner"}} {
		if _, err := table.StartSession(context.Background(), opt); err != nil {
			t.Fatal(err)
		}
	}
	_, newest := asked[2]["version"]
	if len(asked) != 3 || asked[0]["version"] != "1.0.3" || asked[1]["version"] != float64(3) || newest ||
		asked[0]["division"] != "league" || asked[2]["division"] != "beginner" {
		t.Errorf("asked %v", asked)
	}
	for _, opt := range []SessionOptions{{Bot: "mybot", Division: "league", Version: "1.0.3", Number: 3},
		{Bot: "mybot", Division: "league", Version: "1.0"}, {Bot: "mybot", Version: "1.0.3"}} {
		if _, err := table.StartSession(context.Background(), opt); err == nil {
			t.Errorf("%+v: no error", opt)
		}
	}
	if len(asked) != 3 {
		t.Errorf("asked %v", asked)
	}
}

package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/arena/storage"
)

// runBucket is fakeFiles with small objects read whole: the run bucket
// "run" in memory (Read), the bots' files as fakeFiles serves them.
type runBucket struct {
	*fakeFiles
	mu      sync.Mutex
	objects map[string][]byte // "bucket/name"
	reads   map[string]int
	fail    map[string]error // a Read of "bucket/name" fails so
}

func (b *runBucket) Read(_ context.Context, bucket, name string, max int64) ([]byte, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	k := bucket + "/" + name
	b.reads[k]++
	if err := b.fail[k]; err != nil {
		return nil, err
	}
	v, ok := b.objects[k]
	if !ok {
		return nil, storage.ErrNotFound
	}
	if int64(len(v)) > max {
		return nil, fmt.Errorf("over %d", max)
	}
	return v, nil
}

func (b *runBucket) put(k string, v []byte) {
	b.mu.Lock()
	b.objects[k] = v
	b.mu.Unlock()
}

// filed is an open plan of the animals for session sess-1, its run
// request and secret in the run bucket, and the wave config for task
// `task` of a wave of `tables` tables from `first`, perTask to a task.
func filed(t *testing.T, first, tables, perTask, task int, deadline time.Time) (session.Plan, *runBucket, *published, wave) {
	t.Helper()
	wasm := tgenWasm(t)
	files := &fakeFiles{local: map[string]string{}, got: map[string]int{}}
	msg := request{Modules: map[string]string{}, Data: map[string]map[string]string{}}
	var es []session.Entrant
	for _, a := range []string{"badger", "jaguar", "cheetah", "anglerfish", "lynx", "orca"} {
		dir := guests + "tgen/animals/" + a
		if _, err := os.Stat(dir); err != nil {
			continue
		}
		m, err := session.Load(a, wasm, dir)
		if err != nil {
			t.Fatal(err)
		}
		es = append(es, m.Entrant)
		msg.Modules[m.Module] = "gs://bots/modules/" + m.Module
		files.local["bots/modules/"+m.Module] = wasm
		putData(t, &msg, files, m.Data, dir)
	}
	p, err := session.OpenPlan("sess-1", 7, es[0], es[1:], 0)
	if err != nil {
		t.Fatal(err)
	}
	req, _ := json.Marshal(request{V: 1, Plan: p.JSON(), PlanSHA: p.SHA(), Modules: msg.Modules, Data: msg.Data})
	b := &runBucket{fakeFiles: files, objects: map[string][]byte{"run/sessions/sess-1/request.json": req,
		"run/sessions/sess-1/secret": []byte("s3cret")}, reads: map[string]int{}, fail: map[string]error{}}
	pub := &published{}
	w := wave{files: b, records: pub, bucket: "run", session: "sess-1", first: first, tables: tables, perTask: perTask, task: task,
		attempt: 1, execution: "exec-a", deadline: deadline, work: t.TempDir(), now: time.Now,
		log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	return p, b, pub, w
}

// lastRecords is each table's last record published, by table.
func lastRecords(t *testing.T, pub *published) map[string]session.TableRecord {
	t.Helper()
	pub.mu.Lock()
	defer pub.mu.Unlock()
	out := map[string]session.TableRecord{}
	for i, m := range pub.msgs {
		if m["kind"] != "record" {
			continue
		}
		var r session.TableRecord
		if err := json.Unmarshal(pub.data[i], &r); err != nil {
			t.Fatal(err)
		}
		if old, ok := out[m["table"]]; !ok || r.Seq > old.Seq {
			out[m["table"]] = r
		}
	}
	return out
}

func TestWaveNumbers(t *testing.T) {
	for _, c := range []struct {
		first, tables, per, task int
		want                     string
	}{
		{0, 1, 1, 0, "[0]"}, {4, 5, 2, 0, "[4 5]"}, {4, 5, 2, 1, "[6 7]"}, {4, 5, 2, 2, "[8]"}, {4, 5, 2, 3, "[]"},
		{10, 8, 8, 0, "[10 11 12 13 14 15 16 17]"}, {10, 8, 8, 1, "[]"},
	} {
		w := wave{first: c.first, tables: c.tables, perTask: c.per, task: c.task}
		if got := fmt.Sprint(w.numbers()); got != c.want {
			t.Errorf("%+v: %s, want %s", c, got, c.want)
		}
	}
}

// A task plays its own tables of the wave, drawn from the open plan by
// number, until the stop marker is written: their records and hand logs
// are published signed for the plan, with the execution's name and task,
// and neither the plan nor a result is. Only the bots its tables seat
// come down, each once.
func TestWavePlaysItsTablesUntilStopped(t *testing.T) {
	p, b, pub, w := filed(t, 4, 5, 2, 1, time.Now().Add(2*time.Minute))
	w.up = time.Now().Add(-3 * time.Second)
	b.first = func() { time.Sleep(30 * time.Millisecond) } // the fetch takes a while: ready is its end
	go func() {
		for {
			time.Sleep(50 * time.Millisecond)
			if r := lastRecords(t, pub); r["6"].Hands > 20 && r["7"].Hands > 20 {
				b.put("run/sessions/sess-1/stop", nil)
				return
			}
		}
	}()
	if err := w.play(context.Background()); err != nil {
		t.Fatal(err)
	}
	last := lastRecords(t, pub)
	var tables []string
	for k := range last {
		tables = append(tables, k)
	}
	sort.Strings(tables)
	if fmt.Sprint(tables) != "[6 7]" {
		t.Fatalf("records for tables %v", tables)
	}
	for k, r := range last {
		if r.Stop != "stopped" || r.Hands == 0 {
			t.Fatalf("table %s: stop %q after %d hands", k, r.Stop, r.Hands)
		}
		// Its whole timeline: the task's start, its loading record, its
		// bots ready, its hand 1 dealt, its end.
		tm := r.Wall.Times
		order := []string{tm.Up, tm.Loading, tm.Ready, tm.Hand1, tm.Ended}
		if tm.Up != w.up.UTC().Format(time.RFC3339Nano) {
			t.Fatalf("table %s: up %s, the task's %s", k, tm.Up, w.up)
		}
		loading, _ := time.Parse(time.RFC3339Nano, tm.Loading)
		if ready, _ := time.Parse(time.RFC3339Nano, tm.Ready); ready.Sub(loading) < 30*time.Millisecond {
			t.Fatalf("table %s: ready %s, before its fetch ended (loading %s)", k, tm.Ready, tm.Loading)
		}
		var was time.Time
		for _, s := range order {
			at, err := time.Parse(time.RFC3339Nano, s)
			if err != nil || at.Before(was) {
				t.Fatalf("table %s: times %+v (%v)", k, tm, err)
			}
			was = at
		}
	}
	for _, m := range pub.msgs {
		if m["kind"] == "plan" || m["kind"] == "result" {
			t.Fatalf("a %s message from a wave", m["kind"])
		}
		if m["plan_sha"] != p.SHA() || m["execution"] != "exec-a/1" || m["attempt"] != "1" || m["session"] != "sess-1" {
			t.Fatalf("%v", m)
		}
	}
	dirs, _ := os.ReadDir(filepath.Join(w.work, "data"))
	var got, want []string
	for _, d := range dirs {
		got = append(got, d.Name())
	}
	for _, e := range seated(p, []int{6, 7}) {
		if !slices.Contains(want, e.Data) {
			want = append(want, e.Data)
		}
	}
	sort.Strings(got)
	sort.Strings(want)
	if fmt.Sprint(got) != fmt.Sprint(want) {
		t.Fatalf("data fetched %v, the seated bots' %v", got, want)
	}
	for k, n := range b.got {
		if n != 1 {
			t.Fatalf("%s came down %d times", k, n)
		}
	}
}

// Each table's loading record (seq 1) is published before any bot is
// fetched, and the table's own records go on from seq 2, one each.
func TestWaveFilesLoadingBeforeFetching(t *testing.T) {
	_, b, pub, w := filed(t, 4, 5, 2, 1, time.Now().Add(2*time.Minute))
	w.up = time.Now().Add(-time.Second)
	fetchedAt := -1
	b.first = func() {
		pub.mu.Lock()
		fetchedAt = len(pub.msgs)
		pub.mu.Unlock()
		b.put("run/sessions/sess-1/stop", nil) // stopped while it fetches: the tables end at their first poll
	}
	if err := w.play(context.Background()); err != nil {
		t.Fatal(err)
	}
	// Stopped once its bots were down: ready, but no hand 1 dealt.
	for k, r := range lastRecords(t, pub) {
		if tm := r.Wall.Times; r.Hands != 0 || tm.Ready == "" || tm.Hand1 != "" || tm.Ended == "" {
			t.Fatalf("table %s, stopped after its fetch: %d hands, times %+v", k, r.Hands, tm)
		}
	}
	pub.mu.Lock()
	defer pub.mu.Unlock()
	seqs := map[string][]int{}
	for i, m := range pub.msgs {
		if m["kind"] != "record" {
			continue
		}
		var r session.TableRecord
		if err := json.Unmarshal(pub.data[i], &r); err != nil {
			t.Fatal(err)
		}
		if r.Seq == 1 && (r.Wall.Times.Up != w.up.UTC().Format(time.RFC3339Nano) || r.Wall.Times.Loading == "" ||
			r.Wall.Times.Ready != "" || r.Wall.Times.Loading != r.Wall.UpdatedAt) {
			t.Errorf("table %d's first record: times %+v, made %s", r.Table, r.Wall.Times, r.Wall.UpdatedAt)
		}
		if r.Seq == 1 && (r.State != "loading" || i >= fetchedAt) {
			t.Errorf("table %d's first record: state %q, message %d, first fetch after message %d", r.Table, r.State, i, fetchedAt)
		}
		seqs[m["table"]] = append(seqs[m["table"]], r.Seq)
	}
	if len(seqs) != 2 {
		t.Fatalf("records for %v", seqs)
	}
	for k, s := range seqs {
		for i, q := range s {
			if q != i+1 {
				t.Fatalf("table %s: seqs %v", k, s)
			}
		}
	}
}

// A session already stopped when the task starts: no bot is fetched, and
// each table ends with a last record of no hands; the task succeeds.
func TestWaveAlreadyStoppedFetchesNothingAndEndsItsTables(t *testing.T) {
	_, b, pub, w := filed(t, 4, 5, 2, 1, time.Now().Add(2*time.Minute))
	b.local = map[string]string{} // no bot can come down
	b.put("run/sessions/sess-1/stop", []byte("budget\n"))
	if err := w.play(context.Background()); err != nil {
		t.Fatal(err)
	}
	if len(b.got) != 0 {
		t.Fatalf("fetched %v", b.got)
	}
	last := lastRecords(t, pub)
	if len(last) != 2 {
		t.Fatalf("last records %v", last)
	}
	for k, r := range last {
		if r.State != "done" || r.Stop != "stopped" || r.Hands != 0 {
			t.Fatalf("table %s ended %q %q with %d hands", k, r.State, r.Stop, r.Hands)
		}
		if tm := r.Wall.Times; tm.Ready != "" || tm.Hand1 != "" || tm.Loading == "" || tm.Ended == "" {
			t.Fatalf("table %s, no bots fetched: times %+v", k, tm)
		}
	}
}

// A fetch that fails fails each table with its last record, and the task.
func TestWaveFetchFailureEndsItsTables(t *testing.T) {
	_, b, pub, w := filed(t, 4, 5, 2, 1, time.Now().Add(2*time.Minute))
	b.local = map[string]string{}
	if err := w.play(context.Background()); err == nil {
		t.Fatal("a task with no bots succeeded")
	}
	last := lastRecords(t, pub)
	if len(last) != 2 {
		t.Fatalf("last records %v", last)
	}
	for k, r := range last {
		if r.State != "failed" {
			t.Fatalf("table %s left %q", k, r.State)
		}
		if tm := r.Wall.Times; tm.Ready != "" || tm.Hand1 != "" || tm.Ended == "" {
			t.Fatalf("table %s, its fetch failed: times %+v", k, tm)
		}
	}
}

// seated is the challenger and the pool bots at the tables asked for,
// each once: from a pool of nine, two tables seat at most ten of them.
func TestSeated(t *testing.T) {
	var pool []session.Entrant
	for i := range 9 {
		pool = append(pool, session.Entrant{Name: fmt.Sprint("b", i), Module: fmt.Sprint("m", i)})
	}
	p, err := session.OpenPlan("s", 3, session.Entrant{Name: "me", Module: "c"}, pool, 0)
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]bool{"me": true}
	for _, tn := range []int{5, 40} {
		for _, e := range session.DrawTable(p.Seed, tn, 9).Seats {
			if e >= 0 {
				want[pool[e].Name] = true
			}
		}
	}
	got := seated(p, []int{5, 40})
	names := map[string]bool{}
	for _, e := range got {
		names[e.Name] = true
	}
	if len(got) != len(names) || fmt.Sprint(names) != fmt.Sprint(want) || len(got) == 10 {
		t.Fatalf("seated %v, want %v", names, want)
	}
}

// With no stop marker, the tables stop at the deadline; a stop marker
// that can't be read is a "no", not a stop and not a failure.
func TestWaveStopsAtTheDeadline(t *testing.T) {
	_, b, pub, w := filed(t, 0, 1, 1, 0, time.Now().Add(1500*time.Millisecond))
	b.fail["run/sessions/sess-1/stop"] = errors.New("503 try again")
	if err := w.play(context.Background()); err != nil {
		t.Fatal(err)
	}
	if r := lastRecords(t, pub)["0"]; r.Stop != "deadline" || r.Hands == 0 {
		t.Fatalf("stop %q after %d hands", r.Stop, r.Hands)
	}
	if b.reads["run/sessions/sess-1/stop"] == 0 {
		t.Fatal("the stop marker was never read")
	}
}

// A task with no tables of the wave, or started past the deadline, plays
// nothing, reads nothing and succeeds.
func TestWaveWithNothingToPlay(t *testing.T) {
	for name, edit := range map[string]func(*wave){
		"past the last table": func(w *wave) { w.task = 3 },
		"after the deadline":  func(w *wave) { w.deadline = time.Now().Add(-time.Second) },
	} {
		_, b, pub, w := filed(t, 0, 5, 2, 0, time.Now().Add(time.Minute))
		edit(&w)
		if err := w.play(context.Background()); err != nil || len(pub.msgs) != 0 || len(b.reads) != 0 {
			t.Fatalf("%s: %v, %d messages, reads %v", name, err, len(pub.msgs), b.reads)
		}
	}
}

// A request that is not this session's open plan, as the queue filed it,
// or no secret, plays nothing.
func TestWaveRefuses(t *testing.T) {
	for name, c := range map[string]struct {
		edit func(*request, *runBucket, *wave)
		want string
	}{
		"no request":            {func(_ *request, _ *runBucket, w *wave) { w.bucket = "run2" }, "run request"},
		"wrong session":         {func(r *request, _ *runBucket, w *wave) { w.session = "sess-2" }, "for session"},
		"a sha not the queue's": {func(r *request, _ *runBucket, _ *wave) { r.PlanSHA = "abc" }, "sha"},
		"a fixed plan": {func(r *request, _ *runBucket, _ *wave) {
			var p session.Plan
			json.Unmarshal(r.Plan, &p)
			p.Tables, p.Table = 1, []session.TablePlan{session.DrawTable(p.Seed, 0, len(p.Pool))}
			p.HandCap, p.Seconds, p.Grace = 10, 60, 10
			r.Plan, r.PlanSHA = p.JSON(), p.SHA()
		}, "fixed"},
		"version 2":      {func(r *request, _ *runBucket, _ *wave) { r.V = 2 }, "version"},
		"no secret":      {func(_ *request, b *runBucket, _ *wave) { delete(b.objects, "run/sessions/sess-1/secret") }, "secret"},
		"a blank secret": {func(_ *request, b *runBucket, _ *wave) { b.objects["run/sessions/sess-1/secret"] = []byte(" \n") }, "empty"},
	} {
		_, b, pub, w := filed(t, 0, 1, 1, 0, time.Now().Add(time.Minute))
		var r request
		json.Unmarshal(b.objects["run/sessions/sess-1/request.json"], &r)
		c.edit(&r, b, &w)
		if w.bucket == "run" { // filed where this task reads it
			bs, _ := json.Marshal(r)
			b.objects["run/"+w.object("request.json")] = bs
			if s, ok := b.objects["run/sessions/sess-1/secret"]; ok {
				b.objects["run/"+w.object("secret")] = s
			}
		}
		err := w.play(context.Background())
		if err == nil || !strings.Contains(err.Error(), c.want) || len(pub.msgs) != 0 || len(b.got) != 0 {
			t.Fatalf("%s: %v, %d messages, %d downloads", name, err, len(pub.msgs), len(b.got))
		}
	}
	_, b, _, w := filed(t, 0, 1, 1, 0, time.Now().Add(time.Minute))
	b.objects["run/sessions/sess-1/request.json"] = []byte(`{"v":1,"plan":{},"plan_sha":"","modules":{},"data":{},"extra":1}`)
	if err := w.play(context.Background()); err == nil {
		t.Fatal("a request with a field left over")
	}
}

// A cancelled execution (SIGTERM) stops its tables and fails the task.
func TestWaveCancelled(t *testing.T) {
	_, _, pub, w := filed(t, 0, 1, 1, 0, time.Now().Add(time.Minute))
	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		for lastRecords(t, pub)["0"].Hands < 5 {
			time.Sleep(20 * time.Millisecond)
		}
		cancel()
	}()
	if err := w.play(ctx); err == nil {
		t.Fatal("a cancelled task succeeded")
	}
	if r := lastRecords(t, pub)["0"]; r.Stop != "host" {
		t.Fatalf("stop %q", r.Stop)
	}
}

// A bot's reservation raised since the plan (OBGL_SESSION_MEMORY): its
// seats hold the raised memory. Under the plan's, the challenger outgrows
// its seat and the table ends; raised, the table plays on.
func TestWaveRaisedMemory(t *testing.T) {
	play := func(memory map[string]uint64) (session.TableRecord, error) {
		p, b, pub, w := filed(t, 0, 1, 1, 0, time.Now().Add(2*time.Minute))
		p.Challenger.Memory = 1 << 20 // below what it needs to load
		req, _ := json.Marshal(request{V: 1, Plan: p.JSON(), PlanSHA: p.SHA(), Modules: map[string]string{}, Data: map[string]map[string]string{}})
		var old request
		_ = json.Unmarshal(b.objects["run/sessions/sess-1/request.json"], &old)
		var r request
		_ = json.Unmarshal(req, &r)
		r.Modules, r.Data = old.Modules, old.Data
		req, _ = json.Marshal(r)
		b.put("run/sessions/sess-1/request.json", req)
		w.memory = memory
		go func() {
			for lastRecords(t, pub)["0"].Hands < 20 {
				if lastRecords(t, pub)["0"].Stop == "outgrowth" {
					return
				}
				time.Sleep(20 * time.Millisecond)
			}
			b.put("run/sessions/sess-1/stop", nil)
		}()
		err := w.play(context.Background())
		return lastRecords(t, pub)["0"], err
	}
	r, err := play(nil)
	if err != nil || r.Stop != "outgrowth" {
		t.Fatalf("under the plan's reservation: stop %q, %v", r.Stop, err)
	}
	var grew *session.EntryRecord
	for i, e := range r.Entries {
		if e.Challenger && e.Outgrew {
			grew = &r.Entries[i]
		}
	}
	if grew == nil {
		t.Fatalf("no outgrown challenger in %+v", r.Entries)
	}
	p, _, _, _ := filed(t, 0, 1, 1, 0, time.Now())
	r, err = play(map[string]uint64{grew.Name: p.Limits.MemoryBytes})
	if err != nil || r.Stop != "stopped" || r.Hands < 20 {
		t.Fatalf("raised: stop %q after %d hands, %v", r.Stop, r.Hands, err)
	}
	for _, m := range []map[string]uint64{{"nobody": 1 << 30}, {grew.Name: 1 << 10}, {grew.Name: p.Limits.MemoryBytes + 1}} {
		if _, err := play(m); err == nil || !strings.Contains(err.Error(), "OBGL_SESSION_MEMORY") {
			t.Errorf("%v: %v", m, err)
		}
	}
}

// A defender's seat holds it to its reservation (the plan's memory_bytes
// for it): a real module that grows past its 256 MiB faults there, well
// under a seat's limit, and its wave table ends on the outgrowth, the
// entry saying so.
func TestWaveEndsATableWhenADefenderOutgrowsItsReservation(t *testing.T) {
	hog, err := session.Build("../../../testdata/guests/membomb")
	if err != nil {
		t.Fatal(err)
	}
	hogPath := filepath.Join(t.TempDir(), "membomb.wasm")
	if err := os.WriteFile(hogPath, hog, 0o644); err != nil {
		t.Fatal(err)
	}
	files := &fakeFiles{local: map[string]string{}, got: map[string]int{}}
	req := request{V: 1, Modules: map[string]string{}, Data: map[string]map[string]string{}}
	var es []session.Entrant
	for _, b := range []struct{ name, wasm, data string }{
		{"Badger", tgenWasm(t), guests + "tgen/animals/badger"}, {"Hog", hogPath, ""}, {"Jaguar", tgenWasm(t), guests + "tgen/animals/jaguar"},
	} {
		m, err := session.Load(b.name, b.wasm, b.data)
		if err != nil {
			t.Fatal(err)
		}
		es = append(es, m.Entrant)
		req.Modules[m.Module] = "gs://bots/modules/" + m.Module
		files.local["bots/modules/"+m.Module] = b.wasm
		if m.Data != "" {
			putData(t, &req, files, m.Data, b.data)
		}
	}
	es[1].Memory = 256 << 20
	p, err := session.OpenPlan("sess-1", 7, es[0], es[1:], 0)
	if err != nil {
		t.Fatal(err)
	}
	req.Plan, req.PlanSHA = p.JSON(), p.SHA()
	body, _ := json.Marshal(req)
	b := &runBucket{fakeFiles: files, objects: map[string][]byte{"run/sessions/sess-1/request.json": body,
		"run/sessions/sess-1/secret": []byte("s3cret")}, reads: map[string]int{}, fail: map[string]error{}}
	pub := &published{}
	w := wave{files: b, records: pub, bucket: "run", session: "sess-1", first: 0, tables: 1, perTask: 1, task: 0,
		attempt: 1, execution: "exec-a", deadline: time.Now().Add(2 * time.Minute), work: t.TempDir(), now: time.Now,
		log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	if err := w.play(t.Context()); err != nil {
		t.Fatal(err)
	}
	r := lastRecords(t, pub)["0"]
	hogs := 0
	for _, e := range r.Entries {
		if e.Name != "Hog" || e.Fault == "" {
			continue
		}
		hogs++
		if !e.Outgrew || e.Memory > 256<<20 || e.Memory < 128<<20 {
			t.Fatalf("Hog: fault %q, outgrew %v, at %d MiB: want a memory fault at its 256 MiB", e.Fault, e.Outgrew, e.Memory>>20)
		}
	}
	if r.Stop != session.StopOutgrowth || hogs == 0 { // each Hog seat may fault in the hand that ends it
		t.Fatalf("stop %q after %d hands, %d Hog faults in %+v", r.Stop, r.Hands, hogs, r.Entries)
	}
}

// A bot with no reservation in its plan is seated with a whole seat, so
// any raise below that is a lowering.
func TestRaisedFromNoReservation(t *testing.T) {
	p, _, _, _ := filed(t, 0, 1, 1, 0, time.Now())
	p.Pool[0].Memory = 0
	limit := p.Limits.MemoryBytes
	if err := raised(p, map[string]uint64{p.Pool[0].Name: limit / 2}); err == nil {
		t.Fatal("a raise below a whole seat, from none, was taken")
	}
	if err := raised(p, map[string]uint64{p.Pool[0].Name: limit}); err != nil {
		t.Fatal(err)
	}
}

func TestWaveFromEnv(t *testing.T) {
	base := map[string]string{"OBGL_SESSION_ID": "s-1", "OBGL_SESSION_RUN_BUCKET": "run", "OBGL_SESSION_FIRST": "8",
		"OBGL_SESSION_TABLES": "5", "OBGL_SESSION_PER_TASK": "2", "OBGL_SESSION_DEADLINE": "1800000000",
		"CLOUD_RUN_TASK_INDEX": "2", "CLOUD_RUN_TASK_ATTEMPT": "0", "CLOUD_RUN_EXECUTION": "obgl-session-c2m4-abc"}
	env := func(m map[string]string) func(string) string { return func(k string) string { return m[k] } }
	w, err := waveFromEnv(env(base))
	if err != nil || fmt.Sprint(w.numbers()) != "[12]" || w.attempt != 1 || w.deadline.Unix() != 1800000000 ||
		w.execution != "obgl-session-c2m4-abc" || w.bucket != "run" {
		t.Fatalf("%+v %v", w, err)
	}
	m := map[string]string{"OBGL_SESSION_MEMORY": `{"Mine v1": 1073741824}`}
	for a, b := range base {
		m[a] = b
	}
	if w, err := waveFromEnv(env(m)); err != nil || w.memory["Mine v1"] != 1<<30 {
		t.Fatalf("memory: %v %v", w.memory, err)
	}
	for k, v := range map[string]string{"OBGL_SESSION_RUN_BUCKET": "", "OBGL_SESSION_ID": "a/b", "OBGL_SESSION_TABLES": "0",
		"OBGL_SESSION_PER_TASK": "x", "OBGL_SESSION_FIRST": "-1", "OBGL_SESSION_DEADLINE": "", "CLOUD_RUN_TASK_INDEX": "-2",
		"OBGL_SESSION_MEMORY": "[1]"} {
		m := map[string]string{}
		for a, b := range base {
			m[a] = b
		}
		m[k] = v
		if _, err := waveFromEnv(env(m)); err == nil {
			t.Errorf("%s=%q: no error", k, v)
		}
	}
	// Waves are the only way a session is played: no session named is an error, not a plan to pull.
	noID := map[string]string{}
	for a, b := range base {
		noID[a] = b
	}
	delete(noID, "OBGL_SESSION_ID")
	if _, err := waveFromEnv(env(noID)); err == nil || !strings.Contains(err.Error(), "OBGL_SESSION_ID") {
		t.Errorf("no session: %v", err)
	}
}

// A league plan's tables come down as its draw seats them (Plan.Draw):
// both versions of a league of two, and the fish those tables seat.
func TestSeatedLeague(t *testing.T) {
	pool := []session.Entrant{{Name: "v0", Module: "m0", Account: "github:1"}, {Name: "v1", Module: "m1", Account: "github:2"}}
	for i := range 5 {
		pool = append(pool, session.Entrant{Name: fmt.Sprint("f", i), Module: fmt.Sprint("h", i)})
	}
	p, err := session.OpenPlan("s", 3, session.Entrant{Name: "me", Module: "c"}, pool, 2)
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]bool{"me": true}
	for _, e := range p.Draw(9).Seats {
		if e >= 0 {
			want[pool[e].Name] = true
		}
	}
	names := map[string]bool{}
	for _, e := range seated(p, []int{9}) {
		names[e.Name] = true
	}
	if fmt.Sprint(names) != fmt.Sprint(want) || !names["v0"] || !names["v1"] || len(names) != session.Seats {
		t.Fatalf("seated %v, want %v", names, want)
	}
}

package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/pubsub"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// fakePlans is a subscription holding queued messages; it notes each ack
// and lease.
type fakePlans struct {
	mu     sync.Mutex
	queue  []pubsub.Received
	acked  []string
	leases []int // seconds, in order
}

func (f *fakePlans) Pull(context.Context, int) ([]pubsub.Received, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if len(f.queue) == 0 {
		return nil, nil
	}
	m := f.queue[0]
	f.queue = f.queue[1:]
	return []pubsub.Received{m}, nil
}

func (f *fakePlans) Ack(_ context.Context, ids ...string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.acked = append(f.acked, ids...)
	return nil
}

func (f *fakePlans) Lease(_ context.Context, s int, ids ...string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.leases = append(f.leases, s)
	return nil
}

// fakeFiles serves gs:// names from local files, and counts the
// downloads.
type fakeFiles struct {
	mu    sync.Mutex
	local map[string]string // "bucket/name" -> a local file
	got   map[string]int
	first func() // called before the first download, if set
}

func (f *fakeFiles) note(k string) {
	f.mu.Lock()
	if f.first != nil {
		f.first()
		f.first = nil
	}
	f.got[k]++
	f.mu.Unlock()
}

func (f *fakeFiles) Download(_ context.Context, bucket, name, path string) error {
	f.note(bucket + "/" + name)
	src, ok := f.local[bucket+"/"+name]
	if !ok {
		return fmt.Errorf("no gs://%s/%s", bucket, name)
	}
	b, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	os.MkdirAll(filepath.Dir(path), 0o755)
	return os.WriteFile(path, b, 0o644)
}

type published struct {
	mu   sync.Mutex
	msgs []map[string]string
	data [][]byte
}

func (p *published) Publish(_ context.Context, data []byte, attrs map[string]string, _ string) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.msgs, p.data = append(p.msgs, attrs), append(p.data, data)
	return nil
}

const guests = "../../../guests/"

var tgen struct {
	once sync.Once
	path string
	err  error
}

// tgenWasm is tgen's ring module, built once for the tests.
func tgenWasm(t *testing.T) string {
	t.Helper()
	tgen.once.Do(func() {
		b, err := session.Build(guests + "tgen")
		if err != nil {
			tgen.err = err
			return
		}
		dir, _ := os.MkdirTemp("", "sessionjob-test-")
		tgen.path = filepath.Join(dir, "tgen.wasm")
		tgen.err = os.WriteFile(tgen.path, b, 0o644)
	})
	if tgen.err != nil {
		t.Fatal(tgen.err)
	}
	return tgen.path
}

// queued is a plan of x tables of the animals at hand cap hands, its plan
// message as the queue sends it, and the files it names.
func queued(t *testing.T, x, hands int) (session.Plan, []byte, *fakeFiles) {
	t.Helper()
	wasm := tgenWasm(t)
	files := &fakeFiles{local: map[string]string{}, got: map[string]int{}}
	msg := planMessage{V: 1, Secret: "s3cret", Modules: map[string]string{}, Data: map[string]map[string]string{}}
	var es []session.Entrant
	for _, a := range []string{"badger", "jaguar", "cheetah", "anglerfish"} {
		m, err := session.Load(a, wasm, guests+"tgen/animals/"+a)
		if err != nil {
			t.Fatal(err)
		}
		es = append(es, m.Entrant)
		msg.Modules[m.Module] = "gs://bots/modules/" + m.Module
		files.local["bots/modules/"+m.Module] = wasm
		putData(t, &msg, files, m.Data, guests+"tgen/animals/"+a)
	}
	p, err := session.NewPlan("sess-1", 7, x, es[0], es[1:])
	if err != nil {
		t.Fatal(err)
	}
	p.HandCap = hands
	msg.Plan = p.JSON()
	b, err := json.Marshal(msg)
	if err != nil {
		t.Fatal(err)
	}
	return p, b, files
}

// putData puts each file under dir in the bucket as the bots' bucket
// keeps a coach's files, by its sha256, and lists it under its path for
// the data sha.
func putData(t *testing.T, msg *planMessage, files *fakeFiles, sha, dir string) {
	t.Helper()
	list := map[string]string{}
	err := filepath.WalkDir(dir, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(dir, p)
		obj := fmt.Sprintf("bots/data/%x", sha256.Sum256(b))
		files.local[obj], list[filepath.ToSlash(rel)] = p, "gs://"+obj
		return nil
	})
	if err != nil || len(list) == 0 {
		t.Fatalf("data %s: %v, %d files", dir, err, len(list))
	}
	msg.Data[sha] = list
}

func testConfig(t *testing.T, ps *fakePlans, pub *published, files *fakeFiles) config {
	var p plans
	if ps != nil {
		p = ps
	}
	return config{plans: p, records: pub, files: files, work: t.TempDir(), wait: 0, lease: 60, every: 5 * time.Millisecond,
		now: time.Now, log: slog.New(slog.NewTextHandler(io.Discard, nil))}
}

// A queued plan is played and published, plan first and result last, with
// its delivery attempt; the plan is leased while it plays and acked after;
// each module and data directory comes down once.
func TestJobPlaysAQueuedPlan(t *testing.T) {
	p, msg, files := queued(t, 2, 40)
	ps := &fakePlans{queue: []pubsub.Received{{AckID: "a1", ID: "m1", Data: msg, Attributes: map[string]string{"session": p.Session, "plan_sha": p.SHA()},
		DeliveryAttempt: 3}}}
	pub := &published{}
	if err := job(context.Background(), testConfig(t, ps, pub, files)); err != nil {
		t.Fatal(err)
	}
	if n := len(pub.msgs); n < 4 || pub.msgs[0]["kind"] != "plan" || string(pub.data[0]) != string(p.JSON()) || pub.msgs[n-1]["kind"] != "result" {
		t.Fatalf("%d messages, first %v, last %v", n, pub.msgs[0], pub.msgs[n-1])
	}
	for _, m := range pub.msgs {
		if m["attempt"] != "3" || m["plan_sha"] != p.SHA() || m["session"] != p.Session {
			t.Fatalf("%v", m)
		}
	}
	if fmt.Sprint(ps.acked) != "[a1]" || len(ps.leases) == 0 || ps.leases[0] != 60 || contains(ps.leases, 0) {
		t.Fatalf("acked %v, leases %v", ps.acked, ps.leases)
	}
	for k, n := range files.got {
		if n != 1 {
			t.Fatalf("%s came down %d times", k, n)
		}
	}
	if len(files.got) != len(files.local) { // tgen's module, and every file of the four animals' data
		t.Fatalf("downloads %v of %d objects", files.got, len(files.local))
	}
}

func contains(xs []int, x int) bool {
	for _, y := range xs {
		if y == x {
			return true
		}
	}
	return false
}

// A plan message without a dead-letter policy has no delivery attempt: the
// run is attempt 1.
func TestJobAttemptOneWithoutADeliveryCount(t *testing.T) {
	p, msg, files := queued(t, 1, 5)
	ps := &fakePlans{queue: []pubsub.Received{{AckID: "a", ID: "m", Data: msg, Attributes: map[string]string{"session": p.Session, "plan_sha": p.SHA()}}}}
	pub := &published{}
	if err := job(context.Background(), testConfig(t, ps, pub, files)); err != nil {
		t.Fatal(err)
	}
	if pub.msgs[0]["attempt"] != "1" {
		t.Fatalf("attempt %q", pub.msgs[0]["attempt"])
	}
}

// The lease is renewed while the session plays.
func TestJobRenewsTheLease(t *testing.T) {
	p, msg, files := queued(t, 1, 400)
	ps := &fakePlans{queue: []pubsub.Received{{AckID: "a", ID: "m", Data: msg, Attributes: map[string]string{"session": p.Session, "plan_sha": p.SHA()}}}}
	c := testConfig(t, ps, &published{}, files)
	c.every = time.Millisecond
	if err := job(context.Background(), c); err != nil {
		t.Fatal(err)
	}
	if len(ps.leases) < 3 {
		t.Fatalf("leases %v", ps.leases)
	}
}

// Whatever fails before the result is out hands the plan back (a lease of
// 0) and is not acked: a module or data whose bytes are not the plan's,
// a plan whose sha is not the one queued (or none given), a plan
// message for another session, a plan with a field the runner does not
// know, a plan message that is not one.
func TestJobHandsBackOnFailure(t *testing.T) {
	p, msg, files := queued(t, 1, 5)
	other := filepath.Join(t.TempDir(), "other.wasm")
	os.WriteFile(other, []byte("\x00asm\x01\x00\x00\x00"), 0o644)
	var pm map[string]any
	json.Unmarshal(msg, &pm)
	pm["plan"].(map[string]any)["extra"] = 1
	unknown, _ := json.Marshal(pm)
	over := p // a hand-written plan: a defender above the seat limit, signed as queued
	over.Pool = append([]session.Entrant(nil), p.Pool...)
	over.Pool[0].Memory = over.Limits.MemoryBytes + 1
	var om map[string]any
	json.Unmarshal(msg, &om)
	om["plan"] = json.RawMessage(over.JSON())
	overMsg, _ := json.Marshal(om)
	twice := p // table 0 played twice
	twice.Tables, twice.Table = 2, []session.TablePlan{p.Table[0], p.Table[0]}
	om["plan"] = json.RawMessage(twice.JSON())
	twiceMsg, _ := json.Marshal(om)
	open := p // an open plan, signed as queued
	open.Tables, open.Table, open.HandCap = 0, nil, 0
	om["plan"] = json.RawMessage(open.JSON())
	openMsg, _ := json.Marshal(om)
	var bad planMessage // a data file outside its folder, and a data sha with no files
	json.Unmarshal(msg, &bad)
	var dsha string
	for k := range bad.Data {
		dsha = k
	}
	bad.Data[dsha]["../outside"] = "gs://bots/data/x"
	outsideMsg, _ := json.Marshal(bad)
	bad.Data[dsha] = map[string]string{}
	noFilesMsg, _ := json.Marshal(bad)
	sha := p.SHA()
	wrong := "a" + sha[1:] // another sha: its first digit changed
	if sha[0] == 'a' {
		wrong = "b" + sha[1:]
	}
	for name, tc := range map[string]struct {
		data    []byte
		session string
		sha     string
		swap    bool
		want    string
	}{
		"module":        {msg, p.Session, sha, true, "module"},
		"data":          {msg, p.Session, sha, false, "data"},
		"sha":           {msg, p.Session, wrong, false, "the queue's"},
		"no sha":        {msg, p.Session, "", false, "the queue's"},
		"session":       {msg, "sess-2", sha, false, "for session"},
		"unknown field": {unknown, p.Session, sha, false, "unknown field"},
		"not a plan":    {[]byte("[]"), p.Session, sha, false, "plan message"},
		"memory":        {overMsg, p.Session, over.SHA(), false, "above the plan's seat limit"},
		"table twice":   {twiceMsg, p.Session, twice.SHA(), false, "numbered 0"},
		"open plan":     {openMsg, p.Session, open.SHA(), false, "an open plan"},
		"outside":       {outsideMsg, p.Session, sha, false, "not a path inside its folder"},
		"no files":      {noFilesMsg, p.Session, sha, false, "gives no files"},
	} {
		fs := &fakeFiles{local: map[string]string{}, got: map[string]int{}}
		for k, v := range files.local {
			fs.local[k] = v
			if tc.swap && strings.HasPrefix(k, "bots/modules/") {
				fs.local[k] = other
			}
			if name == "data" && strings.HasPrefix(k, "bots/data/") { // every data file's bytes are another's
				fs.local[k] = other
			}
		}
		ps := &fakePlans{queue: []pubsub.Received{{AckID: "a", ID: "m", Data: tc.data, Attributes: map[string]string{"session": tc.session, "plan_sha": tc.sha}}}}
		pub := &published{}
		err := job(context.Background(), testConfig(t, ps, pub, fs))
		if err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Fatalf("%s: %v", name, err)
		}
		if len(ps.acked) != 0 || len(ps.leases) == 0 || ps.leases[len(ps.leases)-1] != 0 {
			t.Fatalf("%s: acked %v, leases %v", name, ps.acked, ps.leases)
		}
		if len(pub.msgs) != 0 {
			t.Fatalf("%s: %d messages published", name, len(pub.msgs))
		}
		if (name == "memory" || name == "table twice" || name == "open plan") && len(fs.got) != 0 { // refused before anything came down
			t.Fatalf("%s: downloads %v", name, fs.got)
		}
	}
}

// A cancelled run (SIGTERM) hands the plan back too.
func TestJobCancelledHandsBack(t *testing.T) {
	p, msg, files := queued(t, 2, 100000)
	ps := &fakePlans{queue: []pubsub.Received{{AckID: "a", ID: "m", Data: msg, Attributes: map[string]string{"session": p.Session, "plan_sha": p.SHA()}}}}
	pub := &published{}
	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		for {
			pub.mu.Lock()
			n := len(pub.msgs)
			pub.mu.Unlock()
			if n > 3 {
				cancel()
				return
			}
			time.Sleep(10 * time.Millisecond)
		}
	}()
	err := job(ctx, testConfig(t, ps, pub, files))
	if !errors.Is(err, context.Canceled) || len(ps.acked) != 0 || ps.leases[len(ps.leases)-1] != 0 {
		t.Fatalf("%v; acked %v, leases %v", err, ps.acked, ps.leases)
	}
}

// held is a subscription whose pulls Pub/Sub holds open until the caller
// gives up.
type held struct{ fakePlans }

func (h *held) Pull(ctx context.Context, _ int) ([]pubsub.Received, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}

// The wait bounds a pull held open too: no plan within it is errNoPlan.
func TestJobWaitBoundsAHeldPull(t *testing.T) {
	c := testConfig(t, nil, &published{}, &fakeFiles{})
	c.plans, c.wait = &held{}, 20*time.Millisecond
	done := make(chan error, 1)
	go func() { done <- job(context.Background(), c) }()
	select {
	case err := <-done:
		if !errors.Is(err, errNoPlan) {
			t.Fatalf("%v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("still pulling 5 s into a 20 ms wait")
	}
}

// No plan within the wait is errNoPlan, which the command takes as done.
func TestJobNoPlan(t *testing.T) {
	err := job(context.Background(), testConfig(t, &fakePlans{}, &published{}, &fakeFiles{}))
	if !errors.Is(err, errNoPlan) {
		t.Fatalf("%v", err)
	}
}

// Each seat plays within its entrant's memory reservation (the plan's
// memory_bytes for it): a defender that grows past its 256 MiB has a
// memory fault there, well under the seat limit, and its table plays on.
func TestJobSeatsWithinTheirReservation(t *testing.T) {
	hog, err := session.Build("../../../testdata/guests/membomb")
	if err != nil {
		t.Fatal(err)
	}
	hogPath := filepath.Join(t.TempDir(), "membomb.wasm")
	if err := os.WriteFile(hogPath, hog, 0o644); err != nil {
		t.Fatal(err)
	}
	files := &fakeFiles{local: map[string]string{}, got: map[string]int{}}
	msg := planMessage{V: 1, Secret: "s3cret", Modules: map[string]string{}, Data: map[string]map[string]string{}}
	var es []session.Entrant
	for _, b := range []struct{ name, wasm, data string }{
		{"Badger", tgenWasm(t), guests + "tgen/animals/badger"}, {"Hog", hogPath, ""}, {"Jaguar", tgenWasm(t), guests + "tgen/animals/jaguar"},
	} {
		m, err := session.Load(b.name, b.wasm, b.data)
		if err != nil {
			t.Fatal(err)
		}
		es = append(es, m.Entrant)
		msg.Modules[m.Module] = "gs://bots/modules/" + m.Module
		files.local["bots/modules/"+m.Module] = b.wasm
		if m.Data != "" {
			putData(t, &msg, files, m.Data, b.data)
		}
	}
	es[1].Memory = 256 << 20
	p, err := session.NewPlan("sess-1", 7, 1, es[0], es[1:])
	if err != nil {
		t.Fatal(err)
	}
	p.HandCap = 20
	msg.Plan = p.JSON()
	b, _ := json.Marshal(msg)
	ps := &fakePlans{queue: []pubsub.Received{{AckID: "a", ID: "m", Data: b, Attributes: map[string]string{"session": p.Session, "plan_sha": p.SHA()}}}}
	pub := &published{}
	if err := job(t.Context(), testConfig(t, ps, pub, files)); err != nil {
		t.Fatal(err)
	}
	var last session.TableRecord
	for i, m := range pub.msgs {
		if m["kind"] == "record" {
			last = session.TableRecord{}
			if err := json.Unmarshal(pub.data[i], &last); err != nil {
				t.Fatal(err)
			}
		}
	}
	hogs := 0
	for _, e := range last.Entries {
		if e.Name != "Hog" {
			continue
		}
		hogs++
		if !strings.Contains(e.Fault, "memory") || e.Memory > 256<<20 || e.Memory < 128<<20 {
			t.Fatalf("Hog: fault %q at %d MiB, want a memory fault at its 256 MiB", e.Fault, e.Memory>>20)
		}
	}
	if hogs == 0 || last.Hands != 20 {
		t.Fatalf("%d hands, %d Hog seats in %+v", last.Hands, hogs, last.Entries)
	}
}

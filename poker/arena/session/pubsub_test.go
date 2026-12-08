package session

import (
	"bytes"
	"compress/gzip"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

type message struct {
	data  []byte
	attrs map[string]string
	key   string
}

// published keeps every message, in order; fail, if set, fails each.
type published struct {
	mu   sync.Mutex
	msgs []message
	fail error
}

func (p *published) Publish(_ context.Context, data []byte, attrs map[string]string, key string) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.fail != nil {
		return p.fail
	}
	p.msgs = append(p.msgs, message{append([]byte(nil), data...), attrs, key})
	return nil
}

// tee is a Sink that gives every call to each of its sinks.
type tee []Sink

func (t tee) Plan(p Plan) error {
	for _, s := range t {
		if err := s.Plan(p); err != nil {
			return err
		}
	}
	return nil
}

func (t tee) Hands(table int, ls []HandLine) error {
	for _, s := range t {
		if err := s.Hands(table, ls); err != nil {
			return err
		}
	}
	return nil
}

func (t tee) Record(r TableRecord) error {
	for _, s := range t {
		if err := s.Record(r); err != nil {
			return err
		}
	}
	return nil
}

// verify checks a message's hmac the way the contract words it, written
// out here rather than through Sign.
func verify(t *testing.T, secret string, m message) {
	t.Helper()
	var keys []string
	for k := range m.attrs {
		if k != "hmac" {
			keys = append(keys, k)
		}
	}
	sort.Strings(keys)
	var b strings.Builder
	b.WriteString("obgl-session-v1\n")
	for _, k := range keys {
		b.WriteString(k + "=" + m.attrs[k] + "\n")
	}
	b.WriteString("\n")
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(b.String()))
	mac.Write(m.data)
	if got := hex.EncodeToString(mac.Sum(nil)); got != m.attrs["hmac"] {
		t.Fatalf("%s seq %s: hmac %s, want %s", m.attrs["kind"], m.attrs["seq"], m.attrs["hmac"], got)
	}
}

func gunzip(t *testing.T, b []byte) []byte {
	t.Helper()
	r, err := gzip.NewReader(bytes.NewReader(b))
	if err != nil {
		t.Fatal(err)
	}
	out, err := io.ReadAll(r)
	if err != nil {
		t.Fatal(err)
	}
	return out
}

const testSecret = "5e5e" + "0123456789abcdef0123456789abcdef0123456789abcdef0123456789ab"

// pubRun plays p into a directory and a PubSub sink at once, then gives
// both the merged result.
func pubRun(t *testing.T, p Plan, pub *published, run Execution) (Dir, error) {
	t.Helper()
	dir := Dir(t.TempDir())
	ps, err := NewPubSub(context.Background(), pub, testSecret, run)
	if err != nil {
		t.Fatal(err)
	}
	c := newClock()
	recs, err := Run(context.Background(), p, Options{Seat: seatTicking(c, 20*time.Millisecond), Sink: tee{dir, ps}, Clock: c})
	if err != nil {
		return dir, err
	}
	m, err := Merge(p, recs)
	if err != nil {
		t.Fatal(err)
	}
	if err := dir.Result(m); err != nil {
		t.Fatal(err)
	}
	return dir, ps.Result(m)
}

func readFile(t *testing.T, path string) []byte {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// checkMessages checks the messages of one run against what Dir wrote:
// the plan first, plan.json's bytes; each table's records in seq order
// from 1, the last tables/<t>.json's bytes; each table's chunks in seq
// order from 0, their lines together hands/<t>.jsonl's bytes, each
// chunk's first and lines its own; the result last, result.json's bytes;
// every message signed, with the run's attempt and start.
func checkMessages(t *testing.T, dir Dir, p Plan, msgs []message, run Execution) {
	t.Helper()
	sha := p.SHA()
	records, chunks := map[int][]message{}, map[int][]message{}
	for i, m := range msgs {
		verify(t, testSecret, m)
		a := m.attrs
		if a["v"] != "1" || a["session"] != p.Session || a["plan_sha"] != sha || a["attempt"] != strconv.Itoa(run.Attempt) ||
			a["started"] != strconv.FormatInt(run.Started.UnixNano(), 10) {
			t.Fatalf("message %d: %v", i, a)
		}
		key := p.Session
		if a["kind"] == "record" || a["kind"] == "hands" {
			key += "/" + a["table"]
		} else if _, ok := a["table"]; ok {
			t.Fatalf("message %d: a %s with a table", i, a["kind"])
		}
		if m.key != key {
			t.Fatalf("message %d: ordering key %q, want %q", i, m.key, key)
		}
		tb, _ := strconv.Atoi(a["table"])
		switch a["kind"] {
		case "plan":
			if i != 0 || a["seq"] != "0" || string(m.data) != string(readFile(t, filepath.Join(string(dir), "plan.json"))) {
				t.Fatalf("message %d: the plan, seq %s", i, a["seq"])
			}
		case "result":
			if i != len(msgs)-1 || a["seq"] != "0" || string(m.data) != string(readFile(t, filepath.Join(string(dir), "result.json"))) {
				t.Fatalf("message %d: the result, seq %s", i, a["seq"])
			}
		case "record":
			records[tb] = append(records[tb], m)
		case "hands":
			chunks[tb] = append(chunks[tb], m)
		default:
			t.Fatalf("message %d: kind %q", i, a["kind"])
		}
	}
	if len(records) != p.Tables || len(chunks) != p.Tables {
		t.Fatalf("records for %d tables, chunks for %d, of %d", len(records), len(chunks), p.Tables)
	}
	for tb, rs := range records {
		for j, m := range rs {
			var r TableRecord
			if err := json.Unmarshal(m.data, &r); err != nil || r.Seq != j+1 || m.attrs["seq"] != strconv.Itoa(j+1) || r.Table != tb {
				t.Fatalf("table %d record %d: seq %s, body seq %d (%v)", tb, j, m.attrs["seq"], r.Seq, err)
			}
		}
		if last := rs[len(rs)-1].data; string(last) != string(readFile(t, filepath.Join(string(dir), "tables", strconv.Itoa(tb)+".json"))) {
			t.Fatalf("table %d: the last record is not tables/%d.json", tb, tb)
		}
	}
	for tb, cs := range chunks {
		var all []byte
		next := 1
		for j, m := range cs {
			body := gunzip(t, m.data)
			all = append(all, body...)
			ls := strings.Split(strings.TrimSuffix(string(body), "\n"), "\n")
			var first HandLine
			json.Unmarshal([]byte(ls[0]), &first)
			if m.attrs["seq"] != strconv.Itoa(j) || m.attrs["first"] != strconv.Itoa(next) || first.Hand != next ||
				m.attrs["lines"] != strconv.Itoa(len(ls)) {
				t.Fatalf("table %d chunk %d: %v, first line's hand %d, %d lines; want hand %d", tb, j, m.attrs, first.Hand, len(ls), next)
			}
			next += len(ls)
		}
		if string(all) != string(readFile(t, filepath.Join(string(dir), "hands", strconv.Itoa(tb)+".jsonl"))) {
			t.Fatalf("table %d: the chunks are not hands/%d.jsonl", tb, tb)
		}
	}
}

// The messages are what Dir writes, signed, numbered and keyed as the
// contract says.
func TestPubSubPublishesWhatDirWrites(t *testing.T) {
	p, pub := plan(t, 3), &published{}
	p.HandCap = 300
	run := Execution{Attempt: 2, Started: time.Unix(1764970000, 123456789)}
	dir, err := pubRun(t, p, pub, run)
	if err != nil {
		t.Fatal(err)
	}
	checkMessages(t, dir, p, pub.msgs, run)
	if n := len(pub.msgs); n < 3*4 {
		t.Fatalf("only %d messages", n)
	}
}

// handCalls counts a sink's non-empty Hands calls.
type handCalls struct{ n int }

func (h *handCalls) Hands(table int, ls []HandLine) error {
	if len(ls) > 0 {
		h.n++
	}
	return nil
}

func (h *handCalls) Plan(Plan) error          { return nil }
func (h *handCalls) Record(TableRecord) error { return nil }

// A Hands call too big for one message goes out as several chunks, still
// numbered from 0 and together the log.
func TestPubSubSplitsBigChunks(t *testing.T) {
	defer func(m int) { MaxChunk = m }(MaxChunk)
	MaxChunk = 8000
	p, pub, run := plan(t, 1), &published{}, Execution{Attempt: 1, Started: time.Unix(1764970000, 0)}
	p.HandCap = 300
	dir, h := Dir(t.TempDir()), &handCalls{}
	ps, err := NewPubSub(context.Background(), pub, testSecret, run)
	if err != nil {
		t.Fatal(err)
	}
	c := newClock()
	recs, err := Run(context.Background(), p, Options{Seat: seatTicking(c, 20*time.Millisecond), Sink: tee{dir, ps, h}, Clock: c})
	if err != nil {
		t.Fatal(err)
	}
	m, _ := Merge(p, recs)
	if err := dir.Result(m); err != nil {
		t.Fatal(err)
	}
	if err := ps.Result(m); err != nil {
		t.Fatal(err)
	}
	checkMessages(t, dir, p, pub.msgs, run)
	chunks := 0
	for _, m := range pub.msgs {
		if m.attrs["kind"] == "hands" {
			chunks++
			if n := len(gunzip(t, m.data)); n > MaxChunk {
				t.Fatalf("a chunk of %d bytes", n)
			}
		}
	}
	if chunks <= h.n {
		t.Fatalf("%d chunks for %d Hands calls: nothing was split", chunks, h.n)
	}
}

// The hmac of a fixed message, for the subscriber's own tests to check
// against: the same inputs must give the same hex there.
func TestSignVector(t *testing.T) {
	attrs := map[string]string{"v": "1", "kind": "record", "session": "s-1", "plan_sha": "ab12", "table": "3", "seq": "7",
		"attempt": "1", "started": "1764970000123456789", "hmac": "ignored"}
	got := Sign([]byte("k3y"), attrs, []byte("{\"seq\":7}\n"))
	if got != signVector {
		t.Fatalf("hmac %s, want %s", got, signVector)
	}
}

// A publish that fails ends the session with that error.
func TestPubSubPublishErrorEndsTheRun(t *testing.T) {
	boom := errors.New("boom")
	_, err := pubRun(t, plan(t, 1), &published{fail: boom}, Execution{Attempt: 1, Started: time.Unix(1, 0)})
	if !errors.Is(err, boom) {
		t.Fatalf("error %v", err)
	}
}

func TestPubSubRefuses(t *testing.T) {
	ctx, pub, run := context.Background(), &published{}, Execution{Attempt: 1, Started: time.Unix(1, 0)}
	if _, err := NewPubSub(ctx, pub, "", run); err == nil {
		t.Fatal("no secret, no error")
	}
	if _, err := NewPubSub(ctx, pub, "k", Execution{Attempt: 0, Started: time.Unix(1, 0)}); err == nil {
		t.Fatal("attempt 0, no error")
	}
	if _, err := NewPubSub(ctx, pub, "k", Execution{Attempt: 1}); err == nil {
		t.Fatal("no start, no error")
	}
	s, _ := NewPubSub(ctx, pub, "k", run)
	if err := s.Record(TableRecord{Seq: 1}); err == nil || len(pub.msgs) != 0 {
		t.Fatalf("a record before the plan: %v, %d sent", err, len(pub.msgs))
	}
	p := plan(t, 1)
	if err := s.Plan(p); err != nil {
		t.Fatal(err)
	}
	if err := s.Plan(p); err == nil {
		t.Fatal("a second plan, no error")
	}
	p.Session = "bad\nid"
	s2, _ := NewPubSub(ctx, pub, "k", run)
	if err := s2.Plan(p); err == nil {
		t.Fatal("a session id with a newline, signed anyway")
	}
}

// A plan filed elsewhere is not published, but the sink signs for it:
// its records carry the plan's sha, and the execution's name when it has
// one. A plan filed, then given again, is refused.
func TestPubSubFiled(t *testing.T) {
	ctx, pub := context.Background(), &published{}
	s, _ := NewPubSub(ctx, pub, "k", Execution{Attempt: 1, Started: time.Unix(1, 0), Name: "exec-1/3"})
	p := plan(t, 1)
	if err := s.Filed(p); err != nil {
		t.Fatal(err)
	}
	if err := s.Record(TableRecord{Table: 0, Seq: 1}); err != nil || len(pub.msgs) != 1 {
		t.Fatalf("%v, %d sent", err, len(pub.msgs))
	}
	m := pub.msgs[0]
	if m.attrs["kind"] != "record" || m.attrs["plan_sha"] != p.SHA() || m.attrs["execution"] != "exec-1/3" {
		t.Fatalf("%v", m.attrs)
	}
	verify(t, "k", m)
	if s.Filed(p) == nil || s.Plan(p) == nil {
		t.Fatal("a second plan after Filed, no error")
	}
	s2, _ := NewPubSub(ctx, pub, "k", Execution{Attempt: 1, Started: time.Unix(1, 0)})
	s2.Filed(p)
	s2.Record(TableRecord{Table: 0, Seq: 1})
	if _, ok := pub.msgs[1].attrs["execution"]; ok {
		t.Fatal("an execution attribute with no name")
	}
}

const signVector = "d30ef4d5f9026e3a22489d49be2b61f1c584c186fca83958a789900341753555"

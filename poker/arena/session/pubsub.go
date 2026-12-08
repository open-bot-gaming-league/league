package session

import (
	"bytes"
	"compress/gzip"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Publisher publishes one message and returns once it is accepted
// (pubsub.Topic).
type Publisher interface {
	Publish(ctx context.Context, data []byte, attrs map[string]string, orderingKey string) error
}

// Execution is one run of a plan: its plan message's delivery attempt
// (1 for the first) and when it started. Every message the run publishes
// carries both, so a reader that sees two runs of one session can tell
// which is newer: the higher attempt, then the later start.
type Execution struct {
	Attempt int
	Started time.Time
	// Name, if set, is which execution and task of a session's job this
	// is (one of several playing a session's tables), sent as the
	// attribute "execution".
	Name string
}

// MaxChunk is the most hand-log bytes one hands message may hold before
// gzip, so that every message stays under Pub/Sub's 10 MB and none unzips
// to more than that. A Hands call with more is sent as several chunks.
var MaxChunk = 8 << 20

// PubSub is a Sink that publishes what Dir writes, as messages to one
// topic, each signed with the session's secret:
//
//   - plan: plan.json;
//   - record: tables/<t>.json as of that write (seq is the record's Seq);
//   - hands: the lines one Hands call adds to hands/<t>.jsonl, gzipped
//     (seq numbers a table's chunks from 0; first and lines say which
//     hands it holds);
//   - result: result.json.
//
// Every message has the attributes v, kind, session, plan_sha, seq,
// attempt and started, and table, first and lines where they apply. hmac
// is the hex HMAC-SHA256, keyed with the secret's bytes as given, of
// Signed(attributes, body). A record or hands message's ordering key is
// "<session>/<table>"; the others' is the session.
type PubSub struct {
	ctx    context.Context
	pub    Publisher
	secret []byte
	run    Execution

	mu     sync.Mutex
	plan   Plan
	sha    string
	chunks map[int]int // table -> its next chunk's seq
}

// NewPubSub is a sink for one execution of a session whose secret is
// secret; its publishes are under ctx.
func NewPubSub(ctx context.Context, pub Publisher, secret string, run Execution) (*PubSub, error) {
	if secret == "" {
		return nil, fmt.Errorf("session: a pubsub sink needs the session's secret")
	}
	if run.Attempt < 1 || run.Started.IsZero() {
		return nil, fmt.Errorf("session: an execution needs an attempt from 1 and a start: %+v", run)
	}
	return &PubSub{ctx: ctx, pub: pub, secret: []byte(secret), run: run, chunks: map[int]int{}}, nil
}

// Signed is what a message's hmac covers: a version line, then a k=v
// line for each attribute but hmac, sorted by name, then an empty line,
// then the body.
func Signed(attrs map[string]string, body []byte) []byte {
	keys := make([]string, 0, len(attrs))
	for k := range attrs {
		if k != "hmac" {
			keys = append(keys, k)
		}
	}
	sort.Strings(keys)
	b := []byte("obgl-session-v1\n")
	for _, k := range keys {
		b = append(b, k+"="+attrs[k]+"\n"...)
	}
	return append(append(b, '\n'), body...)
}

// Sign is the hex HMAC-SHA256 of Signed(attrs, body) keyed with secret.
func Sign(secret []byte, attrs map[string]string, body []byte) string {
	m := hmac.New(sha256.New, secret)
	m.Write(Signed(attrs, body))
	return hex.EncodeToString(m.Sum(nil))
}

// publish signs and sends one message; table < 0 is a session-wide one.
func (s *PubSub) publish(kind string, table, seq int, extra map[string]string, body []byte) error {
	s.mu.Lock()
	p, sha := s.plan, s.sha
	s.mu.Unlock()
	if sha == "" {
		return fmt.Errorf("session: pubsub sink: %s before the plan", kind)
	}
	attrs := map[string]string{"v": "1", "kind": kind, "session": p.Session, "plan_sha": sha, "seq": strconv.Itoa(seq),
		"attempt": strconv.Itoa(s.run.Attempt), "started": strconv.FormatInt(s.run.Started.UnixNano(), 10)}
	if s.run.Name != "" {
		attrs["execution"] = s.run.Name
	}
	key := p.Session
	if table >= 0 {
		attrs["table"] = strconv.Itoa(table)
		key += "/" + attrs["table"]
	}
	for k, v := range extra {
		attrs[k] = v
	}
	for k, v := range attrs {
		if strings.ContainsAny(k, "=\n") || strings.Contains(v, "\n") {
			return fmt.Errorf("session: pubsub sink: attribute %q=%q can't be signed", k, v)
		}
	}
	attrs["hmac"] = Sign(s.secret, attrs, body)
	return s.pub.Publish(s.ctx, body, attrs, key)
}

func (s *PubSub) Plan(p Plan) error {
	s.mu.Lock()
	if s.sha != "" {
		s.mu.Unlock()
		return fmt.Errorf("session: pubsub sink: a second plan")
	}
	s.plan, s.sha = p, p.SHA()
	s.mu.Unlock()
	return s.publish("plan", -1, 0, nil, p.JSON())
}

// Filed is Plan for a plan the session's reader already has (a run
// request it filed): the sink signs its messages for p, but does not
// publish it.
func (s *PubSub) Filed(p Plan) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.sha != "" {
		return fmt.Errorf("session: pubsub sink: a second plan")
	}
	s.plan, s.sha = p, p.SHA()
	return nil
}

func (s *PubSub) Record(r TableRecord) error {
	b, err := recordJSON(r)
	if err != nil {
		return err
	}
	return s.publish("record", r.Table, r.Seq, nil, b)
}

// Hands publishes lines as one chunk, or as several if together they come
// to more than MaxChunk.
func (s *PubSub) Hands(table int, lines []HandLine) error {
	if len(lines) == 0 {
		return nil
	}
	b, err := handsJSONL(lines)
	if err != nil {
		return err
	}
	if len(b) > MaxChunk {
		if len(lines) == 1 {
			return fmt.Errorf("session: pubsub sink: table %d hand %d alone is %d bytes", table, lines[0].Hand, len(b))
		}
		if err := s.Hands(table, lines[:len(lines)/2]); err != nil {
			return err
		}
		return s.Hands(table, lines[len(lines)/2:])
	}
	var z bytes.Buffer
	w := gzip.NewWriter(&z)
	w.Write(b)
	if err := w.Close(); err != nil {
		return err
	}
	// A table's calls come from its own goroutine, one at a time, so its
	// chunks go out in seq order.
	s.mu.Lock()
	seq := s.chunks[table]
	s.chunks[table]++
	s.mu.Unlock()
	return s.publish("hands", table, seq, map[string]string{"first": strconv.Itoa(lines[0].Hand),
		"lines": strconv.Itoa(len(lines))}, z.Bytes())
}

// Result publishes the session's merged result.
func (s *PubSub) Result(m SessionResult) error {
	b, err := resultJSON(m)
	if err != nil {
		return err
	}
	return s.publish("result", -1, 0, nil, b)
}

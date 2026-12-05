package pubsub

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type publishBody struct {
	Messages []struct {
		Data        string            `json:"data"`
		Attributes  map[string]string `json:"attributes"`
		OrderingKey string            `json:"orderingKey"`
	} `json:"messages"`
}

func client(url string) *Client {
	return &Client{Project: "p", Base: url, HTTP: http.DefaultClient, Backoff: []time.Duration{time.Millisecond, time.Millisecond},
		Attempt: 5 * time.Second, Budget: 10 * time.Second}
}

// A try that gets no answer within Attempt is made again, though the
// error it ends with is a deadline's: the call's own context still has
// time.
func TestPublishRetriesASlowAnswer(t *testing.T) {
	var n atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body) // so the server sees the client hang up
		if n.Add(1) == 1 {
			select {
			case <-r.Context().Done():
			case <-time.After(5 * time.Second):
			}
			return
		}
		fmt.Fprint(w, `{"messageIds":["1"]}`)
	}))
	defer srv.Close()
	c := client(srv.URL)
	c.Attempt = 100 * time.Millisecond
	start := time.Now()
	err := c.Topic("t").Publish(context.Background(), []byte("x"), nil, "")
	if took := time.Since(start); err != nil || n.Load() != 2 || took > 2*time.Second {
		t.Fatalf("%v after %d tries in %v", err, n.Load(), took)
	}
}

// The Budget bounds the whole call, its tries and pauses together, however
// many pauses Backoff has left.
func TestPublishBudget(t *testing.T) {
	var n atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		n.Add(1)
		select {
		case <-r.Context().Done():
		case <-time.After(5 * time.Second):
		}
	}))
	defer srv.Close()
	c := client(srv.URL)
	c.Attempt, c.Budget = 100*time.Millisecond, 350*time.Millisecond
	c.Backoff = make([]time.Duration, 100)
	for i := range c.Backoff {
		c.Backoff[i] = 10 * time.Millisecond
	}
	start := time.Now()
	err := c.Topic("t").Publish(context.Background(), []byte("x"), nil, "")
	if took := time.Since(start); err == nil || took > 2*time.Second || n.Load() < 2 || n.Load() > 4 {
		t.Fatalf("%v after %d tries in %v", err, n.Load(), took)
	}
	if !strings.Contains(err.Error(), "no success in 350ms") {
		t.Fatalf("error %v", err)
	}
}

// Publish posts one message, data in base64, to the topic's :publish
// with the token, and wants one id back.
func TestPublish(t *testing.T) {
	var got publishBody
	var path, auth string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		path, auth = r.URL.Path, r.Header.Get("Authorization")
		json.NewDecoder(r.Body).Decode(&got)
		fmt.Fprint(w, `{"messageIds":["1"]}`)
	}))
	defer srv.Close()
	c := client(srv.URL)
	c.Token = func(context.Context) (string, error) { return "tok", nil }
	err := c.Topic("recs").Publish(context.Background(), []byte{0, 1, 0xff}, map[string]string{"kind": "plan"}, "s/1")
	if err != nil {
		t.Fatal(err)
	}
	m := got.Messages[0]
	if path != "/v1/projects/p/topics/recs:publish" || auth != "Bearer tok" || len(got.Messages) != 1 ||
		m.Data != base64.StdEncoding.EncodeToString([]byte{0, 1, 0xff}) || m.Attributes["kind"] != "plan" || m.OrderingKey != "s/1" {
		t.Fatalf("%s %q %+v", path, auth, got)
	}
}

// A 503 or a dropped connection is tried again; a 400 is not, and its
// body is in the error.
func TestPublishRetries(t *testing.T) {
	always := 1 << 20
	for i, tc := range []struct {
		fail  func(w http.ResponseWriter)
		fails int // answers that fail before one that works
		calls int32
		ok    bool
	}{
		{func(w http.ResponseWriter) { w.WriteHeader(503) }, 1, 2, true},
		{func(w http.ResponseWriter) { w.WriteHeader(429) }, 1, 2, true},
		{func(w http.ResponseWriter) {
			c, _, _ := w.(http.Hijacker).Hijack()
			c.Close()
		}, 1, 2, true},
		{func(w http.ResponseWriter) { w.WriteHeader(400); fmt.Fprint(w, "bad topic") }, always, 1, false},
		{func(w http.ResponseWriter) { w.WriteHeader(503) }, always, 3, false}, // past the backoff's two pauses
	} {
		var n atomic.Int32
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if int(n.Add(1)) <= tc.fails {
				tc.fail(w)
				return
			}
			fmt.Fprint(w, `{"messageIds":["1"]}`)
		}))
		err := client(srv.URL).Topic("t").Publish(context.Background(), []byte("x"), nil, "")
		srv.Close()
		if (err == nil) != tc.ok || n.Load() != tc.calls {
			t.Fatalf("case %d: %v after %d calls", i, err, n.Load())
		}
		var e *Error
		if i == 3 && (!errors.As(err, &e) || e.Status != 400 || !strings.Contains(err.Error(), "bad topic")) {
			t.Fatalf("400: %v", err)
		}
	}
}

// A cancelled context stops the retrying.
func TestPublishStopsOnCancel(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(503) }))
	defer srv.Close()
	c := client(srv.URL)
	c.Backoff = []time.Duration{time.Hour}
	ctx, cancel := context.WithCancel(context.Background())
	go func() { time.Sleep(50 * time.Millisecond); cancel() }()
	done := make(chan error)
	go func() { done <- c.Topic("t").Publish(ctx, []byte("x"), nil, "") }()
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("error %v", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("still retrying after the context was cancelled")
	}
}

// The metadata token is asked for with Metadata-Flavor and kept until a
// minute before it expires.
func TestMetadataToken(t *testing.T) {
	var n atomic.Int32
	expires := 3600
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Metadata-Flavor") != "Google" || r.URL.Path != "/computeMetadata/v1/instance/service-accounts/default/token" {
			w.WriteHeader(403)
			return
		}
		n.Add(1)
		fmt.Fprintf(w, `{"access_token":"t%d","expires_in":%d,"token_type":"Bearer"}`, n.Load(), expires)
	}))
	defer srv.Close()
	tok := MetadataToken(srv.URL)
	a, err := tok(context.Background())
	b, _ := tok(context.Background())
	if err != nil || a != "t1" || b != "t1" || n.Load() != 1 {
		t.Fatalf("%q %q %v after %d asks", a, b, err, n.Load())
	}
	expires = 30 // under the minute: never kept
	tok = MetadataToken(srv.URL)
	tok(context.Background())
	if c, _ := tok(context.Background()); c != "t3" {
		t.Fatalf("a token about to expire was kept: %q", c)
	}
}

// Against the emulator (deploy/local/emulators.sh start, then its env):
// a message published comes back from a subscription with its bytes,
// attributes and ordering key.
func TestEmulator(t *testing.T) {
	if os.Getenv("PUBSUB_EMULATOR_HOST") == "" {
		t.Skip("no PUBSUB_EMULATOR_HOST")
	}
	c := New("demo-obgl")
	ctx := context.Background()
	name := fmt.Sprintf("t%d", time.Now().UnixNano())
	put := func(path string, body any) {
		b, _ := json.Marshal(body)
		req, _ := http.NewRequest("PUT", c.Base+"/v1/"+path, strings.NewReader(string(b)))
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		rb, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		if resp.StatusCode != 200 {
			t.Fatalf("PUT %s: %d %s", path, resp.StatusCode, rb)
		}
	}
	topic := c.Topic(name)
	put(topic.Path(), map[string]any{})
	sub := "projects/demo-obgl/subscriptions/" + name
	put(sub, map[string]any{"topic": topic.Path(), "enableMessageOrdering": true})
	data := []byte{0x1f, 0x8b, 0, 0xff, '\n'}
	if err := topic.Publish(ctx, data, map[string]string{"kind": "hands", "seq": "0"}, "s/0"); err != nil {
		t.Fatal(err)
	}
	var out struct {
		ReceivedMessages []struct {
			Message struct {
				Data        string            `json:"data"`
				Attributes  map[string]string `json:"attributes"`
				OrderingKey string            `json:"orderingKey"`
			} `json:"message"`
		} `json:"receivedMessages"`
	}
	if err := c.Call(ctx, "/v1/"+sub+":pull", map[string]any{"maxMessages": 10}, &out); err != nil {
		t.Fatal(err)
	}
	if len(out.ReceivedMessages) != 1 {
		t.Fatalf("%d messages back", len(out.ReceivedMessages))
	}
	m := out.ReceivedMessages[0].Message
	got, _ := base64.StdEncoding.DecodeString(m.Data)
	if string(got) != string(data) || m.Attributes["kind"] != "hands" || m.Attributes["seq"] != "0" || m.OrderingKey != "s/0" {
		t.Fatalf("%+v", m)
	}
}

// A caller waiting while another fetches a token gives up when its own
// context ends, not when the fetch does.
func TestMetadataTokenWaitIsCancellable(t *testing.T) {
	release := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		<-release
		fmt.Fprint(w, `{"access_token":"t","expires_in":3600}`)
	}))
	defer srv.Close()
	defer close(release)
	tok := MetadataToken(srv.URL)
	go tok(context.Background()) // fetching, held by the server
	time.Sleep(50 * time.Millisecond)
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	start := time.Now()
	if _, err := tok(ctx); !errors.Is(err, context.DeadlineExceeded) || time.Since(start) > time.Second {
		t.Fatalf("%v after %v", err, time.Since(start))
	}
}

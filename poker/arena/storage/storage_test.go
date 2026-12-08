package storage

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/gcp"
)

func client(u string) *Client {
	return &Client{Base: u, HTTP: http.DefaultClient,
		Retry: gcp.Retry{Backoff: []time.Duration{time.Millisecond, time.Millisecond}, Attempt: 5 * time.Second}}
}

// fake is a bucket "b" over HTTP: objects by name, and a first GET of
// each object cut short when flaky.
func fake(t *testing.T, objects map[string]string, flaky bool) *httptest.Server {
	var failed sync.Map
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		path := r.URL.EscapedPath()
		switch {
		case strings.HasPrefix(path, "/storage/v1/b/b/o/") && r.URL.Query().Get("alt") == "media":
			name, _ := url.PathUnescape(strings.TrimPrefix(path, "/storage/v1/b/b/o/"))
			body, ok := objects[name]
			if !ok {
				w.WriteHeader(404)
				return
			}
			if _, done := failed.LoadOrStore(name, true); flaky && !done {
				w.Header().Set("Content-Length", fmt.Sprint(len(body)+10))
				fmt.Fprint(w, body[:len(body)/2]) // cut short: the copy fails
				return
			}
			fmt.Fprint(w, body)
		default:
			t.Errorf("unexpected %s %s", r.Method, r.URL)
			w.WriteHeader(400)
		}
	}))
}

// An object comes down whole: an answer cut short is tried again and
// leaves no partial file; a missing object is an error.
func TestDownload(t *testing.T) {
	objects := map[string]string{"data/abc/pilot1.bin": strings.Repeat("w", 1000), "data/abc/sub/m.json": "{}"}
	srv := fake(t, objects, true)
	defer srv.Close()
	c, dir := client(srv.URL), t.TempDir()
	for name, body := range objects {
		path := filepath.Join(dir, filepath.FromSlash(name))
		if err := c.Download(context.Background(), "b", name, path); err != nil {
			t.Fatal(err)
		}
		if b, _ := os.ReadFile(path); string(b) != body {
			t.Fatalf("%s: %d bytes, want %d", name, len(b), len(body))
		}
		if _, err := os.Stat(path + ".part"); err == nil {
			t.Fatalf("%s: a partial file is left", name)
		}
	}
	if err := c.Download(context.Background(), "b", "data/none", filepath.Join(dir, "none")); err == nil {
		t.Fatal("a missing object, no error")
	}
}

// Read is an object's bytes, tried again when cut short; a missing
// object is ErrNotFound and nothing else is; an object over max is an
// error.
func TestRead(t *testing.T) {
	srv := fake(t, map[string]string{"s/stop": "", "s/req": strings.Repeat("r", 100)}, true)
	defer srv.Close()
	c, ctx := client(srv.URL), context.Background()
	if b, err := c.Read(ctx, "b", "s/req", 100); err != nil || string(b) != strings.Repeat("r", 100) {
		t.Fatalf("%q %v", b, err)
	}
	if b, err := c.Read(ctx, "b", "s/stop", 10); err != nil || len(b) != 0 {
		t.Fatalf("an empty object: %q %v", b, err)
	}
	if _, err := c.Read(ctx, "b", "s/none", 10); err != ErrNotFound {
		t.Fatalf("a missing object: %v", err)
	}
	if _, err := c.Read(ctx, "b", "s/req", 99); err == nil || err == ErrNotFound {
		t.Fatalf("an object over max: %v", err)
	}
}

func TestSplit(t *testing.T) {
	if b, n, err := Split("gs://bots/m/abc.wasm"); b != "bots" || n != "m/abc.wasm" || err != nil {
		t.Fatalf("%q %q %v", b, n, err)
	}
	for _, bad := range []string{"bots/x", "gs:///x", "s3://b/x"} {
		if _, _, err := Split(bad); err == nil {
			t.Errorf("%q: no error", bad)
		}
	}
}

// Against fake-gcs-server (deploy/local/emulators.sh start, then its env):
// objects put through its upload API come down under a prefix.
func TestEmulator(t *testing.T) {
	if os.Getenv("STORAGE_EMULATOR_HOST") == "" {
		t.Skip("no STORAGE_EMULATOR_HOST")
	}
	c := New()
	bucket := fmt.Sprintf("t%d", time.Now().UnixNano())
	post := func(u, body string) {
		resp, err := http.Post(c.Base+u, "application/json", strings.NewReader(body))
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != 200 {
			t.Fatalf("POST %s: %d", u, resp.StatusCode)
		}
	}
	post("/storage/v1/b?project=demo-obgl", fmt.Sprintf(`{"name":%q}`, bucket))
	for name, body := range map[string]string{"d/1/a.bin": "aaa", "d/1/s/b.json": "{}", "d/2/c": "c"} {
		post("/upload/storage/v1/b/"+bucket+"/o?uploadType=media&name="+url.QueryEscape(name), body)
	}
	path := filepath.Join(t.TempDir(), "s", "b.json")
	if err := c.Download(context.Background(), bucket, "d/1/s/b.json", path); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(path); string(b) != "{}" {
		t.Fatalf("s/b.json: %q", b)
	}
}

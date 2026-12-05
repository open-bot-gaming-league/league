package storage

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"sort"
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

// fake is a bucket "b" over HTTP: objects by name, listed two a page,
// and a first GET of each object that fails with 503 when flaky.
func fake(t *testing.T, objects map[string]string, flaky bool) *httptest.Server {
	var failed sync.Map
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		path := r.URL.EscapedPath()
		switch {
		case path == "/storage/v1/b/b/o":
			var names []string
			for n := range objects {
				if strings.HasPrefix(n, r.URL.Query().Get("prefix")) {
					names = append(names, n)
				}
			}
			sort.Strings(names)
			from := 0
			fmt.Sscan(r.URL.Query().Get("pageToken"), &from)
			to := min(from+2, len(names))
			var items []string
			for _, n := range names[from:to] {
				items = append(items, fmt.Sprintf(`{"name":%q}`, n))
			}
			next := ""
			if to < len(names) {
				next = fmt.Sprint(to)
			}
			fmt.Fprintf(w, `{"items":[%s],"nextPageToken":%q}`, strings.Join(items, ","), next)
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

// A prefix comes down whole, over pages of the list, each object at its
// name less the prefix; an answer cut short is tried again and leaves no
// partial file.
func TestDownloadPrefix(t *testing.T) {
	objects := map[string]string{"data/abc/pilot1.bin": strings.Repeat("w", 1000), "data/abc/sub/m.json": "{}",
		"data/abc/x": "x", "data/other/y": "y"}
	srv := fake(t, objects, true)
	defer srv.Close()
	dir := t.TempDir()
	n, err := client(srv.URL).DownloadPrefix(context.Background(), "b", "data/abc/", dir)
	if err != nil || n != 1003 {
		t.Fatalf("%d bytes, %v", n, err)
	}
	var got []string
	filepath.WalkDir(dir, func(p string, d os.DirEntry, err error) error {
		if !d.IsDir() {
			rel, _ := filepath.Rel(dir, p)
			b, _ := os.ReadFile(p)
			got = append(got, rel+"="+fmt.Sprint(len(b)))
		}
		return nil
	})
	if fmt.Sprint(got) != "[pilot1.bin=1000 sub/m.json=2 x=1]" {
		t.Fatalf("%v", got)
	}
}

// Nothing under the prefix is an error, and so is a name that would land
// outside the directory.
func TestDownloadPrefixRefuses(t *testing.T) {
	srv := fake(t, map[string]string{"p/../../evil": "x"}, false)
	defer srv.Close()
	c := client(srv.URL)
	if _, err := c.DownloadPrefix(context.Background(), "b", "q/", t.TempDir()); err == nil {
		t.Fatal("an empty prefix, no error")
	}
	if _, err := c.DownloadPrefix(context.Background(), "b", "p/", t.TempDir()); err == nil || !strings.Contains(err.Error(), "outside") {
		t.Fatalf("a name leaving the directory: %v", err)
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
	dir := t.TempDir()
	if n, err := c.DownloadPrefix(context.Background(), bucket, "d/1/", dir); err != nil || n != 5 {
		t.Fatalf("%d bytes, %v", n, err)
	}
	if b, _ := os.ReadFile(filepath.Join(dir, "s", "b.json")); string(b) != "{}" {
		t.Fatalf("s/b.json: %q", b)
	}
	if _, err := os.Stat(filepath.Join(dir, "c")); err == nil {
		t.Fatal("an object outside the prefix came down")
	}
}

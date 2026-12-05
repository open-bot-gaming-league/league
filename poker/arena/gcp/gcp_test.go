package gcp

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
)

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

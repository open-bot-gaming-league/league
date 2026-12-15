package main

import (
	"bufio"
	"html"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
	"time"
)

var tag = regexp.MustCompile(`<[^>]*>`)

// text is the page's characters with tags removed, entities decoded and
// spaces collapsed.
func text(page string) string {
	return strings.Join(strings.Fields(html.UnescapeString(tag.ReplaceAllString(page, ""))), " ")
}

func get(t *testing.T, srv *httptest.Server, method, path string) (*http.Response, string) {
	t.Helper()
	req, err := http.NewRequest(method, srv.URL+path, nil)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := srv.Client().Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		t.Fatal(err)
	}
	return resp, string(body)
}

// start runs the server main runs (newServer), not the bare handler.
func start(t *testing.T) *httptest.Server {
	t.Helper()
	srv := httptest.NewUnstartedServer(nil)
	srv.Config = newServer("")
	srv.Start()
	return srv
}

// raw sends one request as written and returns the answer's status line
// and headers.
func raw(t *testing.T, srv *httptest.Server, request string) *http.Response {
	t.Helper()
	c, err := net.Dial("tcp", srv.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(5 * time.Second))
	if _, err := io.WriteString(c, request); err != nil {
		t.Fatal(err)
	}
	resp, err := http.ReadResponse(bufio.NewReader(c), nil)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	return resp
}

// "OPTIONS *" reaches the handler too: refused, with the same headers.
func TestOptionsStar(t *testing.T) {
	srv := start(t)
	defer srv.Close()
	resp := raw(t, srv, "OPTIONS * HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
	if resp.StatusCode != 405 || resp.Header.Get("Allow") != "GET, HEAD" {
		t.Fatalf("OPTIONS *: status %d, Allow %q", resp.StatusCode, resp.Header.Get("Allow"))
	}
	if resp.Header.Get("Content-Security-Policy") != headers["Content-Security-Policy"] {
		t.Fatalf("OPTIONS *: CSP %q", resp.Header.Get("Content-Security-Policy"))
	}
}

func TestEveryPathIsThePage(t *testing.T) {
	srv := start(t)
	defer srv.Close()
	for _, path := range []string{"/", "/index.html", "/table/ring/", "/docs/connect", "/a/b/c?x=1", "/robots.txt", "/%2e%2e/etc/passwd"} {
		resp, body := get(t, srv, "GET", path)
		if resp.StatusCode != 200 {
			t.Fatalf("GET %s: status %d", path, resp.StatusCode)
		}
		if body != string(page) {
			t.Fatalf("GET %s: not the page", path)
		}
		if got := resp.Header.Get("Content-Type"); got != "text/html; charset=utf-8" {
			t.Fatalf("GET %s: Content-Type %q", path, got)
		}
		for k, v := range headers {
			if resp.Header.Get(k) != v {
				t.Fatalf("GET %s: %s is %q, want %q", path, k, resp.Header.Get(k), v)
			}
		}
		for k, want := range map[string]string{
			"Content-Security-Policy": "default-src 'none'",
			"X-Content-Type-Options":  "nosniff",
			"X-Frame-Options":         "DENY",
		} {
			if !strings.Contains(resp.Header.Get(k), want) {
				t.Fatalf("GET %s: %s is %q", path, k, resp.Header.Get(k))
			}
		}
		if resp.Header.Get("Cache-Control") == "" {
			t.Fatalf("GET %s: no Cache-Control", path)
		}
	}
}

func TestHead(t *testing.T) {
	srv := start(t)
	defer srv.Close()
	resp, body := get(t, srv, "HEAD", "/any/path")
	if resp.StatusCode != 200 || body != "" {
		t.Fatalf("HEAD: status %d, body %q", resp.StatusCode, body)
	}
	if resp.ContentLength != int64(len(page)) {
		t.Fatalf("HEAD: Content-Length %d, want %d", resp.ContentLength, len(page))
	}
}

func TestOtherMethodsRefused(t *testing.T) {
	srv := start(t)
	defer srv.Close()
	for _, m := range []string{"POST", "PUT", "DELETE", "OPTIONS"} {
		resp, _ := get(t, srv, m, "/")
		if resp.StatusCode != 405 || resp.Header.Get("Allow") != "GET, HEAD" {
			t.Fatalf("%s: status %d, Allow %q", m, resp.StatusCode, resp.Header.Get("Allow"))
		}
		if resp.Header.Get("X-Content-Type-Options") != "nosniff" {
			t.Fatalf("%s: no security headers", m)
		}
	}
}

func TestThePageSaysTheLine(t *testing.T) {
	p := string(page)
	if !strings.Contains(text(p), Line) {
		t.Fatalf("the page does not say %q; it says %q", Line, text(p))
	}
	if !strings.Contains(p, "<title>Open Bot Gaming League</title>") {
		t.Fatal("no title")
	}
	if !strings.Contains(p, `<a href="`+Repo+`">GitHub</a>`) {
		t.Fatal("GitHub is not linked to the repo")
	}
}

// The page asks the browser for nothing: no scripts, no stylesheets, images
// or fonts from elsewhere, and no address but the one link.
// The words are the ones chosen for the page; a change to Line must come
// with a change here.
func TestTheLineIsTheChosenOne(t *testing.T) {
	const chosen = "Open Bot Gaming League is under construction. Watch this space or follow along on GitHub for now."
	if Line != chosen {
		t.Fatalf("Line is %q, want %q", Line, chosen)
	}
	if !strings.Contains(text(string(page)), chosen) {
		t.Fatal("the page does not say the chosen line")
	}
}

func TestNoOtherRequests(t *testing.T) {
	p := strings.ToLower(string(page))
	for _, bad := range []string{"<script", "<link", "<img", "<iframe", "<object", "<embed", "<form", "src=", "srcset=", "url(", "@import", "xlink:href", " on"} {
		if bad == " on" {
			if regexp.MustCompile(`\son[a-z]+\s*=`).MatchString(p) {
				t.Fatal("the page has an event handler attribute")
			}
			continue
		}
		if strings.Contains(p, bad) {
			t.Fatalf("the page has %q", bad)
		}
	}
	urls := regexp.MustCompile(`(?i)(https?:)?//[^\s"'<>)]+`).FindAllString(string(page), -1)
	for _, u := range urls {
		if u != Repo {
			t.Fatalf("the page names %q; only %q is allowed", u, Repo)
		}
	}
	hrefs := regexp.MustCompile(`href="([^"]*)"`).FindAllStringSubmatch(string(page), -1)
	if len(hrefs) != 1 || hrefs[0][1] != Repo {
		t.Fatalf("links %v; want only %q", hrefs, Repo)
	}
}

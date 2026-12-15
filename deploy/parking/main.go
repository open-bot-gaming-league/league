// Command parking serves the league's parking page: one static page,
// the same for every path, while the league itself is in development.
package main

import (
	"bytes"
	_ "embed"
	"html/template"
	"log"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"time"
)

// Repo is the only place the page links to.
const Repo = "https://github.com/open-bot-gaming-league/league"

// Line is the page's message. The word GitHub in it links to Repo.
const Line = "Open Bot Gaming League is under construction. Watch this space or follow along on GitHub for now."

//go:embed index.html
var pageTemplate string

// page is the rendered page, built once at start.
var page = render()

var linkWord = regexp.MustCompile(`\bGitHub\b`)

func render() []byte {
	t := template.Must(template.New("page").Parse(pageTemplate))
	// Escape the line, then link the word GitHub in it.
	line := linkWord.ReplaceAllLiteralString(template.HTMLEscapeString(Line),
		`<a href="`+template.HTMLEscapeString(Repo)+`">GitHub</a>`)
	var b bytes.Buffer
	if err := t.Execute(&b, struct {
		Text string
		Line template.HTML
	}{Line, template.HTML(line)}); err != nil {
		panic(err)
	}
	return b.Bytes()
}

// headers are set on every answer.
var headers = map[string]string{
	"Content-Security-Policy":    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
	"X-Content-Type-Options":     "nosniff",
	"X-Frame-Options":            "DENY",
	"Referrer-Policy":            "no-referrer",
	"Cross-Origin-Opener-Policy": "same-origin",
}

func handler(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	for k, v := range headers {
		h.Set(k, v)
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		h.Set("Allow", "GET, HEAD")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	h.Set("Content-Type", "text/html; charset=utf-8")
	h.Set("Content-Length", strconv.Itoa(len(page)))
	h.Set("Cache-Control", "public, max-age=300")
	// For HEAD, net/http sends the headers and drops the body.
	w.Write(page)
}

// newServer is the server main runs, so tests reach the same settings.
func newServer(addr string) *http.Server {
	return &http.Server{
		Addr:    addr,
		Handler: http.HandlerFunc(handler),
		// Otherwise net/http answers "OPTIONS *" itself, without the
		// handler's headers or its 405.
		DisableGeneralOptionsHandler: true,
		ReadHeaderTimeout:            5 * time.Second,
		ReadTimeout:                  10 * time.Second,
		WriteTimeout:                 10 * time.Second,
		IdleTimeout:                  60 * time.Second,
		MaxHeaderBytes:               16 << 10,
	}
}

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	log.Printf("parking page on :%s", port)
	log.Fatal(newServer(":" + port).ListenAndServe())
}

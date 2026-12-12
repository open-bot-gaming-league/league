package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"net/http/httptest"
)

// A recording is a watched table as the page reads it: api/info, then the
// state api/new answered and the states each api/next answered, in order.
// The page plays one back with no server (static/replay.js), so a page can
// show a table with nothing running behind it.
type recording struct {
	Info   json.RawMessage   `json:"info"`
	States []json.RawMessage `json:"states"`
}

// record plays hands hands at a table only watched, opened with seed (the
// same seed seats the same bots and deals the same cards), through the
// server's own API, and writes the recording as JSON: every hand played,
// never the end (the page plays on). It stops early at a table that ends;
// it says how many hands it recorded.
func record(s *server, page fs.FS, seed string, hands int, out io.Writer) (int, error) {
	h := s.handler(page)
	ask := func(method, path string, body any) (json.RawMessage, error) {
		var in io.Reader
		if body != nil {
			b, err := json.Marshal(body)
			if err != nil {
				return nil, err
			}
			in = bytes.NewReader(b)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, httptest.NewRequest(method, path, in))
		if w.Code != http.StatusOK {
			return nil, fmt.Errorf("ringtable record: %s %s: %d %s", method, path, w.Code, bytes.TrimSpace(w.Body.Bytes()))
		}
		return w.Body.Bytes(), nil
	}
	var rec recording
	var err error
	if rec.Info, err = ask("GET", "/api/info", nil); err != nil {
		return 0, err
	}
	st, err := ask("POST", "/api/new", map[string]any{"seed": seed})
	if err != nil {
		return 0, err
	}
	rec.States = append(rec.States, st)
	var at struct {
		Table string `json:"table"`
		Hand  int    `json:"hand"`
		Done  bool   `json:"done"`
	}
	for len(rec.States) <= hands {
		if err := json.Unmarshal(st, &at); err != nil {
			return 0, err
		}
		if st, err = ask("POST", "/api/next", map[string]any{"table": at.Table, "hand": at.Hand}); err != nil {
			return 0, err
		}
		if err := json.Unmarshal(st, &at); err != nil {
			return 0, err
		}
		if at.Done {
			// A table that has played its most hands says so at the next ask, with no new hand: the
			// recording ends at its last hand, and the page plays on from the first again.
			break
		}
		rec.States = append(rec.States, st)
	}
	return len(rec.States) - 1, json.NewEncoder(out).Encode(rec)
}

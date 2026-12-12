package sdk

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"testing"
)

// reportLeague serves a session's two answers as the league does for a
// program token: the fixture in testdata/report, which the league's own
// test checks is what its server answers (mcp/test_session_web.py), or
// edited by one. stats: the boards' status (0: 200 and the file).
func reportLeague(t *testing.T, edit func(one map[string]any), stats int) *Table {
	t.Helper()
	read := func(name string) map[string]any {
		var v map[string]any
		data, err := os.ReadFile("testdata/report/" + name + ".json")
		if err != nil {
			t.Fatal(err)
		}
		if err := json.Unmarshal(data, &v); err != nil {
			t.Fatal(err)
		}
		return v
	}
	one, st := read("one"), read("stats")
	if edit != nil {
		edit(one)
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer tok" || r.Method != "GET" {
			t.Errorf("%s %s with %q", r.Method, r.URL.Path, r.Header.Get("Authorization"))
		}
		switch r.URL.EscapedPath() {
		case "/table/sessions/api/s/alices":
			json.NewEncoder(w).Encode(one)
		case "/table/sessions/api/s/alices/stats":
			if !slices.Contains(seatsOf(one), r.URL.Query().Get("seat")) {
				w.WriteHeader(http.StatusNotFound)
				fmt.Fprint(w, `{"error": "no such session"}`)
				return
			}
			if stats != 0 {
				w.WriteHeader(stats)
				fmt.Fprint(w, `{"error": "no such session"}`)
				return
			}
			json.NewEncoder(w).Encode(st)
		default:
			w.WriteHeader(http.StatusNotFound)
			fmt.Fprint(w, `{"error": "no such session"}`)
		}
	}))
	t.Cleanup(srv.Close)
	return &Table{URL: srv.URL + "/table/", Token: "tok"}
}

func TestSessionReportSaysTheResultAndEachOpponent(t *testing.T) {
	r, err := reportLeague(t, nil, 0).SessionReport(context.Background(), "alices", "")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{
		"session alices (Jaguar): done, 2 tables",
		"80 hands, +1530.1 bb, +1912.6 bb/100 ± 1117.1 (+795.5 to +3029.7), place 1 of 4 by net a hand",
		"you: VPIP 49%, PFR 29%",
		"vs Anglerfish (x2): 80 hands, VPIP 32%, PFR 22%; you won +440.9 bb from it (+2214.5 bb/100 over the 20 pots you both played); its own net +76.9 bb",
	}
	got := r.Lines()
	if len(got) != 6 || strings.Join(got[:4], "\n") != strings.Join(want, "\n") {
		t.Fatalf("lines:\n%s\nwant first:\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
	if r.Boards == nil || len(r.Boards.Opponents) != 3 || r.Defense || len(r.Log) == 0 {
		t.Fatalf("report %+v", r)
	}
}

func TestSessionReportSaysWhyItStoppedAndWhoStoodUp(t *testing.T) {
	edit := func(one map[string]any) {
		one["session"].(map[string]any)["compute"] = map[string]any{"stop": "wall_max"}
		log := one["log"].([]any)
		for i := range FaultsShown + 2 {
			log = append(log, map[string]any{"table": i, "hand": 3, "text": fmt.Sprintf("Table %d: Jaguar stood up: out of fuel", i), "field": "entries.fault"})
		}
		one["log"] = log
	}
	r, err := reportLeague(t, edit, 0).SessionReport(context.Background(), "alices", "")
	if err != nil {
		t.Fatal(err)
	}
	lines := r.Lines()
	if !strings.HasSuffix(lines[0], ", stopped by the 5-minute limit") {
		t.Errorf("head %q: the league's words for wall_max", lines[0])
	}
	if lines[2] != "Table 0: Jaguar stood up: out of fuel" || lines[2+FaultsShown] != "... and 2 more stood up" {
		t.Errorf("faults:\n%s", strings.Join(lines, "\n"))
	}
}

func TestSessionReportWithNoBoardsYet(t *testing.T) {
	r, err := reportLeague(t, nil, http.StatusNotFound).SessionReport(context.Background(), "alices", "")
	if err != nil || r.Boards != nil {
		t.Fatalf("%v %+v", err, r.Boards)
	}
	if lines := r.Lines(); lines[len(lines)-1] != "no boards yet" {
		t.Errorf("lines %q", lines)
	}
	_, err = reportLeague(t, nil, http.StatusInternalServerError).SessionReport(context.Background(), "alices", "")
	var te *TableError
	if !errors.As(err, &te) || te.Status != http.StatusInternalServerError {
		t.Errorf("a failed read of the boards: %v", err)
	}
}

func TestSessionReportOfNoSessionOfYours(t *testing.T) {
	l := reportLeague(t, nil, 0)
	_, err := l.SessionReport(context.Background(), "bobs", "")
	var te *TableError
	if !errors.As(err, &te) || te.Status != http.StatusNotFound {
		t.Errorf("another account's session: %v", err)
	}
	for _, id := range []string{"", "alices/stats", "a?b", "a#b"} {
		if _, err := l.SessionReport(context.Background(), id, ""); err == nil || !strings.Contains(err.Error(), "not a session id") {
			t.Errorf("%q: %v", id, err)
		}
	}
}

func seatsOf(one map[string]any) []string {
	var out []string
	for _, s := range one["seats"].([]any) {
		out = append(out, s.(string))
	}
	return out
}

func TestSessionReportOfADefenseSaysWhoseNumbersAreWhose(t *testing.T) {
	edit := func(one map[string]any) {
		one["defense"] = true
		one["seats"] = []any{"Badger", "Otter"}
		row := one["row"].(map[string]any)
		row["se_bb_per_100"], row["place"], row["players"] = nil, nil, nil
	}
	l := reportLeague(t, edit, 0)
	r, err := l.SessionReport(context.Background(), "alices", "Otter")
	if err != nil {
		t.Fatal(err)
	}
	lines := r.Lines()
	if lines[0] != "session alices (defending: Badger, Otter): done, 2 tables" ||
		!strings.HasPrefix(lines[1], "your versions together: 80 hands, +1530.1 bb, +1912.6 bb/100") || strings.Contains(lines[1], "so far") ||
		!slices.Contains(lines, "boards from Otter's seat:") {
		t.Errorf("lines:\n%s", strings.Join(lines, "\n"))
	}
	if _, err := l.SessionReport(context.Background(), "alices", "Jaguar"); err == nil || !strings.Contains(err.Error(), "not a seat of yours") {
		t.Errorf("a seat not yours: %v", err)
	}
}

func TestSessionReportPrintsABotsOwnWordsEscaped(t *testing.T) {
	edit := func(one map[string]any) {
		one["log"] = append(one["log"].([]any), map[string]any{"table": 0, "hand": 3, "field": "entries.fault",
			"text": "Table 0: Jaguar stood up: \x1b]0;pwned\x07\x1b[2J\u202eevil\nnext"})
	}
	r, err := reportLeague(t, edit, 0).SessionReport(context.Background(), "alices", "")
	if err != nil {
		t.Fatal(err)
	}
	want := `Table 0: Jaguar stood up: \x1b]0;pwned\a\x1b[2J\u202eevil\nnext`
	if got := r.Lines()[2]; got != want {
		t.Errorf("got  %q\nwant %q", got, want)
	}
	if got := Plain("next\xff"); got != `next\xff` { // JSON can't carry the byte; Plain is the SDK's for any text
		t.Errorf("an invalid byte: %q", got)
	}
	if Plain("A♠ 10,000 hands ± 1.0") != "A♠ 10,000 hands ± 1.0" {
		t.Error("printable text changed")
	}
}

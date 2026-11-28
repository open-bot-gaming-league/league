package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/engine/league"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// TestProgressLines: the lines, exactly: a sandboxed seat's pair with
// every field, a pair of native seats without the metered ones, and the
// table's line summing each seat's pairs.
func TestProgressLines(t *testing.T) {
	var b bytes.Buffer
	p := newProgress(&b)
	metered := &league.Usage{Fuel: 5_000_000, BytesRead: 4096, ReadCalls: 12, ReadTime: 1500 * time.Microsecond, LoadTime: 2750 * time.Millisecond}
	p.pair(league.PairDone{Done: 1, Of: 3, Seats: [2]int{0, 2}, Names: [2]string{"lark v2", "Dove"},
		Result: sdk.Result{Hands: 1000}, Wall: 61234567 * time.Microsecond, CPU: 70 * time.Second,
		Side: [2]league.PairSide{{Decisions: 900, Act: 3 * time.Second, Usage: metered}, {Decisions: 1100, Act: 40 * time.Second}}})
	p.pair(league.PairDone{Done: 2, Of: 3, Seats: [2]int{1, 2}, Names: [2]string{"Ox", "Dove"},
		Result: sdk.Result{Hands: 1000}, Wall: 2 * time.Second, CPU: -1,
		Side: [2]league.PairSide{{Decisions: 800, Act: time.Second}, {Decisions: 1000, Act: 30 * time.Second}}})
	cpu := 90.25
	rec := &league.Record{
		Seats:    []league.Seat{{Seat: 0, Bot: league.Bot{Name: "lark v2"}}, {Seat: 1, Bot: league.Bot{Name: "Ox"}}, {Seat: 2, Bot: league.Bot{Name: "Dove"}}, {Seat: 3, Bot: league.Bot{Name: "Clam"}}},
		Pairs:    make([]league.Pair, 3),
		Measured: league.Measured{WallS: 64.5, CPUS: &cpu},
	}
	p.done(rec)
	want := strings.Join([]string{
		`{"severity":"INFO","message":"pair 1/3 done: seat 0 lark v2 vs seat 2 Dove, 1000 hands in 61.2 s","event":"pair","done":1,"of":3,"wall_s":61.235,"hands":1000,"cpu_s":70,` +
			`"sides":[{"seat":0,"name":"lark v2","decisions":900,"act_s":3,"fuel":5000000,"read_calls":12,"read_bytes":4096,"read_s":0.002,"load_s":2.75},` +
			`{"seat":2,"name":"Dove","decisions":1100,"act_s":40}]}`,
		`{"severity":"INFO","message":"pair 2/3 done: seat 1 Ox vs seat 2 Dove, 1000 hands in 2.0 s","event":"pair","done":2,"of":3,"wall_s":2,"hands":1000,"cpu_s":null,` +
			`"sides":[{"seat":1,"name":"Ox","decisions":800,"act_s":1},{"seat":2,"name":"Dove","decisions":1000,"act_s":30}]}`,
		`{"severity":"INFO","message":"table done: 3 pairs in 64.5 s wall, 90.2 s CPU","event":"table done","pairs":3,"wall_s":64.5,"cpu_s":90.25,"seats":[` +
			`{"seat":0,"name":"lark v2","pairs":1,"decisions":900,"act_s":3,"fuel":5000000,"read_calls":12,"read_bytes":4096,"read_s":0.002,"load_s":2.75},` +
			`{"seat":1,"name":"Ox","pairs":1,"decisions":800,"act_s":1},` +
			`{"seat":2,"name":"Dove","pairs":2,"decisions":2100,"act_s":70},` +
			`{"seat":3,"name":"Clam","decisions":0,"act_s":0}]}`,
	}, "\n") + "\n"
	if got := b.String(); got != want {
		t.Errorf("lines:\n%s\nwant:\n%s", got, want)
	}
}

// TestStageLines: staging's line, exactly: staged, and not.
func TestStageLines(t *testing.T) {
	var b bytes.Buffer
	p := newProgress(&b)
	p.stage(stageResult{Staged: true, Files: 2, Bytes: 442_533_157, Elapsed: 1250 * time.Millisecond})
	p.stage(stageResult{Why: "17179869184 bytes, over the staging budget of 4294967296", Files: 3, Bytes: 17179869184})
	want := `{"severity":"INFO","message":"staged the challenger's data: 2 files, 442533157 bytes in 1.2 s (354.0 MB/s)","event":"stage","staged":true,"files":2,"bytes":442533157,"seconds":1.25,"mb_per_s":354}` + "\n" +
		`{"severity":"WARNING","message":"the challenger's data is not staged: 17179869184 bytes, over the staging budget of 4294967296; it plays from where it is","event":"stage","staged":false,"why":"17179869184 bytes, over the staging budget of 4294967296","files":3,"bytes":17179869184}` + "\n"
	if got := b.String(); got != want {
		t.Errorf("lines:\n%s\nwant:\n%s", got, want)
	}
}

// checkProgress: a played table's progress lines are a line for each of
// its pairs, counted 1 to N, then the table's, whose seats add up to the
// record's use.
func checkProgress(t *testing.T, lines string, rec *league.Record) {
	t.Helper()
	var got []map[string]any
	for _, l := range strings.Split(strings.TrimSuffix(lines, "\n"), "\n") {
		var m map[string]any
		if err := json.Unmarshal([]byte(l), &m); err != nil {
			t.Fatalf("line %q: %v", l, err)
		}
		got = append(got, m)
	}
	n := len(rec.Pairs)
	if len(got) != n+1 {
		t.Fatalf("%d lines for %d pairs:\n%s", len(got), n, lines)
	}
	for i, m := range got[:n] {
		if m["event"] != "pair" || m["done"] != float64(i+1) || m["of"] != float64(n) || m["hands"] != float64(rec.HandsPerPair) {
			t.Errorf("line %d: %v", i, m)
		}
	}
	done := got[n]
	seats, _ := done["seats"].([]any)
	if done["event"] != "table done" || done["wall_s"] != rec.Measured.WallS || len(seats) != len(rec.Seats) {
		t.Fatalf("the table's line: %v", done)
	}
	for i, s := range seats {
		if d := s.(map[string]any)["decisions"]; d != float64(rec.Usage[i].Decisions) {
			t.Errorf("seat %d: %v decisions, the record has %d", i, d, rec.Usage[i].Decisions)
		}
	}
}

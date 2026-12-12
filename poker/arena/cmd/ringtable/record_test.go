package main

import (
	"bytes"
	"encoding/json"
	"reflect"
	"testing"
	"testing/fstest"
	"time"
)

// A recording is what the page reads from a watched table: api/info, then
// the state api/new answers (hand 0) and each api/next's (hands 1 to n),
// every seat's cards showing; the same seed records the same table, as a
// served table with that seed plays it.
func TestRecordIsTheWatchedTableAsThePageReadsIt(t *testing.T) {
	page := fstest.MapFS{"index.html": {Data: []byte("page")}}
	rec := func() (recording, []state) {
		var b bytes.Buffer
		if n, err := record(newServer(pool(), 100, 4, time.Hour), page, "11", 5, &b); err != nil || n != 5 {
			t.Fatal(n, err)
		}
		var r recording
		if err := json.Unmarshal(b.Bytes(), &r); err != nil {
			t.Fatal(err)
		}
		var sts []state
		for _, raw := range r.States {
			var st state
			if err := json.Unmarshal(raw, &st); err != nil {
				t.Fatal(err)
			}
			st.Table = "" // each recording opens its own table
			sts = append(sts, st)
		}
		return r, sts
	}
	r, sts := rec()
	var in info
	if err := json.Unmarshal(r.Info, &in); err != nil || in.BigBlind == 0 || len(in.Pool) != 2 {
		t.Fatalf("info %s: %v", r.Info, err)
	}
	if len(sts) != 6 {
		t.Fatalf("%d states, want hand 0 and 5 hands", len(sts))
	}
	for k, st := range sts {
		if st.Hand != k || !st.Over || st.Seed != 11 {
			t.Fatalf("state %d: hand %d over %v seed %d", k, st.Hand, st.Over, st.Seed)
		}
		if k > 0 {
			allCards(t, st)
			checkHand(t, st)
		}
	}
	// The table a server plays at that seed, hand for hand.
	ts := serve(t, newServer(pool(), 100, 4, time.Hour))
	st := open(t, ts, 11)
	id := st.Table
	for k := 1; k < len(sts); k++ {
		call(t, ts, "POST", "/api/next", map[string]any{"table": id, "hand": st.Hand}, fresh(&st))
		st.Table = ""
		if !reflect.DeepEqual(st, sts[k]) {
			t.Fatalf("hand %d: the recording and the served table differ", k)
		}
	}
	if _, again := rec(); !reflect.DeepEqual(again, sts) {
		t.Fatal("two recordings with one seed differ")
	}
	// A table that ends first (its most hands, 3) ends the recording at its last hand, not at its end.
	var b bytes.Buffer
	if n, err := record(newServer(pool(), 3, 4, time.Hour), page, "11", 5, &b); err != nil || n != 3 {
		t.Fatalf("a table of 3 hands, 5 asked: %d recorded, %v", n, err)
	}
}

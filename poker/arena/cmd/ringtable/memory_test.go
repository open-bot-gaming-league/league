package main

import (
	"errors"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// A pool bot whose sandbox fails to start gives back the memory it took
// for it: a chair given to it is refused, and the server holds what it
// held before, however many times it is tried.
func TestABotThatFailsToStartGivesItsMemoryBack(t *testing.T) {
	s, ts, _ := versionServer(t)
	for i := range s.pool {
		s.pool[i].reserve = 100 << 20
	}
	s.mem = &budget{limit: 1 << 40}
	owner := "github:1"
	st := openPlay(t, ts, owner)
	held := heldMiB(s)
	s.pool[0].Seat = func() (sdk.Bot, error) { return nil, errors.New("no sandbox") } // the table's pool is the server's
	for range 3 {
		if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": owner, "chair": 2, "to": "bot:" + s.pool[0].Name}, nil); c == 200 {
			t.Fatalf("a chair given to a bot that can't start: %d", c)
		}
	}
	if heldMiB(s) != held {
		t.Fatalf("after three bots failed to start: %d MiB held, %d before", heldMiB(s), held)
	}
}

// A replacement takes the server's memory while it has room, and leaves
// the table's spare free for a replacement when the server is full: two
// versions that did not load, at a table on a server with room, are both
// replaced, and the spare holds nothing.
func TestReplacementsTakeTheServersMemoryWhileItHasRoom(t *testing.T) {
	f := serveFiles(t)
	s, ts, _ := versionServer(t)
	for i := range s.pool {
		s.pool[i].reserve = 100 << 20
	}
	s.mem = &budget{limit: 1 << 40}
	owner := "github:1"
	st := openPlay(t, ts, owner)
	for _, c := range []int{1, 2} {
		v := versionOf(t, f, "Mine v1", "bad", guest(t, "../../testdata/guests/ctorerr"), "")
		if _, code := toVersion(t, ts, st, owner, c, v); code != 200 {
			t.Fatalf("chair %d to a version: %d", c, code)
		}
	}
	loaded(t, s)
	st = toOwnersTurn(t, ts, st, owner, 0)
	st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	for _, c := range []int{1, 2} {
		if n := st.Seats[c].Name; n == "Mine v1" || n == "" || st.Seats[c].Loading != "" {
			t.Fatalf("chair %d after its version stood up: %+v", c, st.Seats[c])
		}
	}
	s.mu.Lock()
	tb := s.tables[st.Table]
	s.mu.Unlock()
	if used := tb.spare.used.Load(); used != 0 || heldMiB(s) != 600 {
		t.Fatalf("on a server with room: %d MiB of the spare used, %d MiB held (want the spare and five bots)", used>>20, heldMiB(s))
	}
}

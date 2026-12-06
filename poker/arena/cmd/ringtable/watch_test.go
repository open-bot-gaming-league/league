package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

// openWatch opens a table to watch, as owner: theirs, with no chair.
func openWatch(t *testing.T, ts *httptest.Server, owner string) state {
	t.Helper()
	var st state
	if c := call(t, ts, "POST", "/api/new", map[string]any{"owner": owner}, &st); c != 200 {
		t.Fatalf("new, to watch: %d", c)
	}
	return st
}

// allCards checks that every seat of a hand shows its cards.
func allCards(t *testing.T, st state) {
	t.Helper()
	for c, s := range st.Seats {
		if len(s.Cards) != 2 {
			t.Fatalf("hand %d, watched: chair %d shows %v", st.Hand, c, s.Cards)
		}
	}
}

// An owner who opens a table to watch owns it: its seed is never shown, it
// is their table (api/info's mine) and no one else's, and while every
// chair is a bot they see every seat's cards and deal its hands, moving
// for none. They sit down in a chair of that same table: from the next
// hand they play it, see only their own cards (and the others' at a
// showdown), and the table waits for their moves.
func TestOwnerWatchesThenSits(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openWatch(t, ts, owner)
	if !st.Owner || st.You != nil || st.Seed != 0 || st.Stood || st.Arriving {
		t.Fatalf("a watched table of the owner's: owner %v you %v seed %d stood %v arriving %v", st.Owner, st.You, st.Seed, st.Stood, st.Arriving)
	}
	var in info
	if call(t, ts, "GET", "/api/info?owner="+owner, nil, &in); in.Mine != st.Table {
		t.Fatalf("mine %q, want the watched table %q", in.Mine, st.Table)
	}
	if c := call(t, ts, "GET", "/api/state?table="+st.Table+"&owner=github:2", nil, nil); c != http.StatusNotFound {
		t.Fatalf("another owner asks for it: %d", c)
	}
	if c := call(t, ts, "GET", "/api/state?table="+st.Table, nil, nil); c != http.StatusNotFound {
		t.Fatalf("no owner asks for it: %d", c)
	}
	for range 3 {
		call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
		if !st.Over || st.Legal != nil {
			t.Fatalf("hand %d, watched, stopped: over %v legal %+v", st.Hand, st.Over, st.Legal)
		}
		allCards(t, st)
	}
	move := map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand, "step": st.Step, "kind": "fold"}
	if c := call(t, ts, "POST", "/api/act", move, nil); c != http.StatusConflict {
		t.Fatalf("a move by the owner in no chair: %d", c)
	}
	table, hand, bot := st.Table, st.Hand, st.Seats[3].Name
	st = chairTo(t, ts, st, owner, 3, "me")
	if st.Table != table || st.Hand != hand || st.You == nil || *st.You != 3 || !st.Arriving || st.Stood || !st.Owner {
		t.Fatalf("sitting down: table %s hand %d you %v arriving %v stood %v", st.Table, st.Hand, st.You, st.Arriving, st.Stood)
	}
	if st.Seats[3].Name != bot {
		t.Fatalf("chair 3 before the next hand: %q, want the bot %q", st.Seats[3].Name, bot)
	}
	for c := range seats { // no bot was queued for a chair the owner left: they held none
		if c != 3 && st.Seats[c].Name == "You" {
			t.Fatalf("chair %d is the owner's", c)
		}
	}
	st = toOwnersTurn(t, ts, st, owner, 3)
	if st.Table != table || st.Seats[3].Name != "You" || st.Arriving || st.Legal == nil {
		t.Fatalf("hand %d in chair 3: table %s %q arriving %v legal %+v", st.Hand, st.Table, st.Seats[3].Name, st.Arriving, st.Legal)
	}
	sight(t, st, 3, true)
	st = chairTo(t, ts, st, owner, 3, "bot") // up again: only watching, they see every card from the next hand
	for range 2 {
		call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
		if !st.Stood || st.Legal != nil {
			t.Fatalf("hand %d after standing up: stood %v legal %+v", st.Hand, st.Stood, st.Legal)
		}
		allCards(t, st)
	}
}

// A watching owner gives a chair to their agent, as at a table they play
// at. Once the AI sits down the owner sees no seat's cards but at a
// showdown, though they sit in no chair, and the AI sees only its own.
func TestWatchingOwnersAgent(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openWatch(t, ts, owner)
	code := invite(t, ts, st, owner, 2)
	var j state
	if c := call(t, ts, "POST", "/api/join", map[string]any{"seat": code, "name": "Claude"}, fresh(&j)); c != 200 || j.Owner {
		t.Fatalf("join: %d, owner %v", c, j.Owner)
	}
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
	for k := 0; ; k++ {
		if st.Seats[2].Name != "Claude" {
			t.Fatalf("hand %d: chair 2 %q", st.Hand, st.Seats[2].Name)
		}
		for c, s := range st.Seats {
			if want := st.Showdown && !s.Folded; (len(s.Cards) == 2) != want {
				t.Fatalf("the owner's view, hand %d (showdown %v): chair %d shows %v", st.Hand, st.Showdown, c, s.Cards)
			}
		}
		var a state
		call(t, ts, "GET", "/api/state?seat="+code, nil, fresh(&a))
		sight(t, a, 2, true)
		if a.Owner || a.Legal == nil && !a.Over {
			t.Fatalf("the AI's view, hand %d: owner %v, legal %+v over %v", a.Hand, a.Owner, a.Legal, a.Over)
		}
		if k == 4 {
			return
		}
		if st.Over {
			call(t, ts, "POST", "/api/next", map[string]any{"seat": code, "hand": st.Hand}, fresh(&st))
		} else {
			kind := "fold"
			if a.Legal.Check {
				kind = "check"
			}
			call(t, ts, "POST", "/api/act", map[string]any{"seat": code, "hand": a.Hand, "step": a.Step, "kind": kind}, nil)
		}
		call(t, ts, "GET", "/api/state?table="+st.Table+"&owner="+owner, nil, fresh(&st))
	}
}

// A table opened with a seed is only watched, whoever opens it: its seed
// shows, anyone with its id may watch it, and no one says who holds its
// chairs.
func TestSeededTableIsOnlyWatched(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	var st state
	if c := call(t, ts, "POST", "/api/new", map[string]any{"owner": "github:1", "seed": "77"}, &st); c != 200 {
		t.Fatalf("new with a seed: %d", c)
	}
	if st.Owner || st.Seed != 77 || st.You != nil {
		t.Fatalf("a seeded table: owner %v seed %d you %v", st.Owner, st.Seed, st.You)
	}
	if c := call(t, ts, "GET", "/api/state?table="+st.Table+"&owner=github:2", nil, nil); c != 200 {
		t.Fatalf("another owner watches it: %d", c)
	}
	if c := call(t, ts, "POST", "/api/chair", map[string]any{"table": st.Table, "owner": "github:1", "chair": 1, "to": "me"}, nil); c != http.StatusConflict {
		t.Fatalf("a chair of a table only watched: %d", c)
	}
	var in info
	if call(t, ts, "GET", "/api/info?owner=github:1", nil, &in); in.Mine != "" {
		t.Fatalf("a seeded table is the owner's: mine %q", in.Mine)
	}
}

// An owner has one table: watching a new one closes the one they played
// at, and playing a new one closes the one they watched.
func TestWatchReplacesPlayTable(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	play := openPlay(t, ts, owner)
	watch := openWatch(t, ts, owner)
	if c := call(t, ts, "GET", "/api/state?table="+play.Table+"&owner="+owner, nil, nil); c != http.StatusNotFound {
		t.Fatalf("the play table after watching a new one: %d", c)
	}
	openPlay(t, ts, owner)
	if c := call(t, ts, "GET", "/api/state?table="+watch.Table+"&owner="+owner, nil, nil); c != http.StatusNotFound {
		t.Fatalf("the watched table after playing a new one: %d", c)
	}
}

// The owner's names are kept for them on a table they only watch, as on
// one they play at: AIs that join before the owner sits down, calling
// themselves "You" and "host", are "You 2" and "host 2", and the owner,
// once seated, is "You" to themselves and "Host" to the AIs.
func TestWatchKeepsOwnersNames(t *testing.T) {
	_, ts, _ := seatServer(t, 40)
	owner := "github:1"
	st := openWatch(t, ts, owner)
	codes := map[int]string{1: invite(t, ts, st, owner, 1)}
	codes[2] = invite(t, ts, st, owner, 2)
	for c, name := range map[int]string{1: "You", 2: "host"} {
		if r := call(t, ts, "POST", "/api/join", map[string]any{"seat": codes[c], "name": name}, nil); r != 200 {
			t.Fatalf("join as %q: %d", name, r)
		}
	}
	st = chairTo(t, ts, st, owner, 4, "me")
	call(t, ts, "POST", "/api/next", map[string]any{"table": st.Table, "owner": owner, "hand": st.Hand}, fresh(&st))
	if got := [3]string{st.Seats[1].Name, st.Seats[2].Name, st.Seats[4].Name}; got != [3]string{"You 2", "host 2", "You"} {
		t.Fatalf("hand %d, the owner's view of chairs 1, 2 and 4: %q", st.Hand, got)
	}
	var a state
	call(t, ts, "GET", "/api/state?seat="+codes[1], nil, fresh(&a))
	if a.Seats[4].Name != "Host" || a.Seats[1].Name != "You 2" {
		t.Fatalf("the AI's view: chair 4 %q, chair 1 %q", a.Seats[4].Name, a.Seats[1].Name)
	}
}

package main

import (
	"encoding/json"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// sections counts withSection's modules in this process: each is new,
// however often a test runs (-count).
var sections atomic.Int64

// withSection is wasm with a custom section carrying a number no other
// call's carries: another module, another sha, that compiles as wasm does.
func withSection(wasm []byte) []byte {
	body := append([]byte{4, 'n', 'o', 't', 'e'}, strconv.FormatInt(sections.Add(1), 10)...)
	out := append([]byte{}, wasm...)
	return append(append(out, 0, byte(len(body))), body...)
}

// A version's compiled module is kept ready once no seat holds it, among
// the last ones let go: past those, the least recently let go is dropped.
// One still seated never is, however many come and go beside it.
func TestTheLastVersionsLetGoAreKeptReady(t *testing.T) {
	f := serveFiles(t)
	s, ts, logged := versionServer(t)
	s.versions.Ready = 1
	owner := "github:1"
	st := openPlay(t, ts, owner)
	wasm := guest(t, seatsGuest)
	stays := versionOf(t, f, "Stays", "stays", withSection(wasm), "")
	st, _ = toVersion(t, ts, st, owner, 3, stays)
	loaded(t, s)
	st = toSitting(t, ts, st, owner, 3, "Stays")
	var shas []string
	for n := 1; n <= 3; n++ {
		name := "Mine v" + strconv.Itoa(n)
		v := versionOf(t, f, name, "mine"+strconv.Itoa(n), withSection(wasm), "")
		shas = append(shas, v.Module)
		var code int
		if st, code = toVersion(t, ts, st, owner, 2, v); code != 200 {
			t.Fatalf("%s: %d", name, code)
		}
		loaded(t, s)
		st = toSitting(t, ts, st, owner, 2, name)
		st = chairTo(t, ts, st, owner, 2, "bot")
		for st.Seats[2].Name == name {
			st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
		}
	}
	if st.Seats[3].Name != "Stays" {
		t.Fatalf("chair 3 is %q", st.Seats[3].Name)
	}
	mine := append([]string{stays.Module}, shas...)
	var dropped []string
	for _, line := range strings.Split(logged.String(), "\n") {
		var l struct{ Msg, Key string }
		// The process's programs are one cache: other tests' are let go too.
		if json.Unmarshal([]byte(line), &l) == nil && l.Msg == "program dropped" && slices.Contains(mine, l.Key) {
			dropped = append(dropped, l.Key)
		}
	}
	if want := shas[:2]; !slices.Equal(dropped, want) {
		t.Fatalf("dropped %v, want the first two versions' %v (and never %s, seated)", dropped, want, stays.Module)
	}
}

// A version seated at two chairs, once compiled and once from the league's
// artifact, holds two programs: when the artifact's seat stands up while
// the compiled one sits on, its program is let go of, and with none kept
// ready dropped; the compiled one is not.
func TestEachSeatLetsGoOfItsOwnProgram(t *testing.T) {
	f := serveFiles(t)
	s, ts, logged := versionServer(t)
	s.versions.Ready = 0
	owner := "github:1"
	st := openPlay(t, ts, owner)
	wasm := withSection(guest(t, seatsGuest))
	native, err := arena.Precompile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	raw := versionOf(t, f, "Raw", "raw", wasm, "")
	art := versionOf(t, f, "Art", "art", wasm, "")
	art.Files.Native = f.put("/native/art", native)
	st, _ = toVersion(t, ts, st, owner, 2, raw)
	st, _ = toVersion(t, ts, st, owner, 3, art)
	loaded(t, s)
	st = toSitting(t, ts, st, owner, 2, "Raw")
	st = toSitting(t, ts, st, owner, 3, "Art")
	st = chairTo(t, ts, st, owner, 3, "bot")
	for st.Seats[3].Name == "Art" {
		st = toOwnersTurn(t, ts, playOn(t, ts, st, owner), owner, 0)
	}
	if st.Seats[2].Name != "Raw" {
		t.Fatalf("chair 2 is %q", st.Seats[2].Name)
	}
	var dropped []string
	for _, line := range strings.Split(logged.String(), "\n") {
		var l struct{ Msg, Key string }
		if json.Unmarshal([]byte(line), &l) == nil && l.Msg == "program dropped" && strings.HasPrefix(l.Key, raw.Module) {
			dropped = append(dropped, l.Key)
		}
	}
	if len(dropped) != 1 || !strings.HasPrefix(dropped[0], raw.Module+" native ") {
		t.Fatalf("dropped %v, want the artifact's program alone", dropped)
	}
}

package session

import (
	"os"
	"sync"
	"testing"

	"github.com/bytecodealliance/wasmtime-go/v51"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// programs are the wasm bots the tests seat, each built once: the house
// bots from ../guests, the test guests from ../testdata/guests, and
// hand-written ones from WebAssembly text.
var programs = struct {
	sync.Mutex
	m map[string]*arena.Program
}{m: map[string]*arena.Program{}}

func program(t *testing.T, name string) *arena.Program {
	t.Helper()
	programs.Lock()
	defer programs.Unlock()
	if p := programs.m[name]; p != nil {
		return p
	}
	var wasm []byte
	var err error
	if wat, ok := wats[name]; ok {
		wasm, err = wasmtime.Wat2Wasm(wat)
	} else {
		dir := "../testdata/guests/" + name
		if _, err := os.Stat("../guests/" + name); err == nil {
			dir = "../guests/" + name
		}
		wasm, err = Build(dir)
	}
	if err != nil {
		t.Fatalf("%s: %v", name, err)
	}
	p, err := arena.Compile(wasm)
	if err != nil {
		t.Fatalf("%s: %v", name, err)
	}
	programs.m[name] = p
	return p
}

// wats are hand-written guests: a heads-up module (ABI version 1) that
// checks or calls, and a version 2 module whose every reply is an error
// longer than its buffer.
var wats = map[string]string{
	"headsup":  watGuest(1, "(if (result i64) (i32.load (i32.const 68)) (then (i64.const 0x100000000)) (else (i64.const 0x200000000)))"),
	"badreply": watGuest(2, "(i64.const 0x8000000040000000)"),
}

func watGuest(version int, act string) string {
	return `(module (memory (export "memory") 2) (func (export "_initialize"))
		(func (export "obgl_abi") (result i32) (i32.const ` + string(rune('0'+version)) + `))
		(func (export "obgl_buffer") (result i32) (i32.const 0))
		(func (export "obgl_start") (result i64) (i64.const 0))
		(func (export "obgl_act") (param i32) (result i64) ` + act + `))`
}

// seats loads a bot for each name; the test closes them.
func seats(t *testing.T, names ...string) []sdk.Bot {
	t.Helper()
	var bs []sdk.Bot
	for _, n := range names {
		b, err := Seat(program(t, n), nil)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { b.Close() })
		bs = append(bs, b)
	}
	return bs
}

// pool replaces defenders with fresh callers.
func pool(t *testing.T) func(int) (sdk.Bot, error) {
	return func(int) (sdk.Bot, error) { return seats(t, "caller")[0], nil }
}

// Ring guests play a full table: every decision their own legal move, and
// nobody stands up. The raisers bet, so hands go past a check-down; the
// seats guest checks every State's Button and Seats against the rest of
// it.
func TestWasmTable(t *testing.T) {
	ps := seats(t, "caller", "raiser", "caller", "raiser", "caller", "seats")
	res, err := Play(Config{Seed: 11, Players: ps, HandCap: 60})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 60 || res.Stopped != "cap" || len(res.Entries) != 6 {
		t.Fatalf("%d hands (%s), %d entries", res.Hands, res.Stopped, len(res.Entries))
	}
	for _, e := range res.Entries {
		r := e.Player.(*arena.Bot).Report()
		if r.Fault != nil || r.Decisions == 0 || r.Played != r.Decisions {
			t.Fatalf("chair %d: %d decisions, %d played, first error %q, fault %v", e.Chair, r.Decisions, r.Played, r.FirstError, r.Fault)
		}
	}
	netsAddUp(t, res)
}

// Defenders that run out of fuel, trap, or break the ABI in a reply stand
// up after the hand they broke in, and a fresh defender takes each chair.
func TestWasmDefendersStandUp(t *testing.T) {
	ps := seats(t, "caller", "fuelburn", "recurse", "badreply", "raiser", "caller")
	res, err := Play(Config{Seed: 11, Players: ps, Replace: pool(t), HandCap: 60})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 60 || res.Stopped != "cap" || len(res.Entries) != 9 {
		t.Fatalf("%d hands (%s), %d entries", res.Hands, res.Stopped, len(res.Entries))
	}
	want := map[int]arena.FaultKind{1: arena.FaultMatchFuel, 2: arena.FaultTrap, 3: arena.FaultABI}
	for chair, kind := range want {
		e := res.Entries[chair]
		if e.Fault == nil || e.Fault.Kind != kind || e.To != e.Fault.Hand {
			t.Fatalf("chair %d: %+v, want a %s fault in its last hand", chair, e, kind)
		}
	}
	for _, e := range res.Entries[6:] {
		f, ok := want[e.Chair]
		if !ok || e.Fault != nil || e.From != res.Entries[e.Chair].To+1 || e.To != 60 {
			t.Fatalf("replacement %+v (for a %s fault)", e, f)
		}
		delete(want, e.Chair)
	}
	netsAddUp(t, res)
}

// A challenger that traps ends the table after that hand.
func TestWasmChallengerFault(t *testing.T) {
	ps := seats(t, "caller", "raiser", "caller", "recurse", "raiser", "caller")
	res, err := Play(Config{Seed: 11, Players: ps, Challenger: 3, Replace: pool(t), HandCap: 60})
	if err != nil {
		t.Fatal(err)
	}
	c := res.Entries[3]
	if res.Stopped != "fault" || c.Fault == nil || c.Fault.Kind != arena.FaultTrap || res.Hands != c.Fault.Hand || len(res.Entries) != 6 {
		t.Fatalf("%d hands (%s), challenger %+v", res.Hands, res.Stopped, c)
	}
	netsAddUp(t, res)
}

// A heads-up module fails to load at a ring: as a defender it is replaced
// before the first hand, and as the challenger the table never starts.
func TestWasmHeadsUpModuleRefused(t *testing.T) {
	ps := seats(t, "caller", "raiser", "headsup", "caller", "raiser", "caller")
	res, err := Play(Config{Seed: 11, Players: ps, Replace: pool(t), HandCap: 5})
	if err != nil {
		t.Fatal(err)
	}
	if e := res.Entries[2]; e.Fault == nil || e.Fault.Kind != arena.FaultABI || e.Fault.Decision != 0 || e.To != 0 || len(res.Entries) != 7 {
		t.Fatalf("the heads-up defender: %+v; %d entries", e, len(res.Entries))
	}
	ps = seats(t, "headsup", "raiser", "caller", "caller", "raiser", "caller")
	res, err = Play(Config{Seed: 11, Players: ps, HandCap: 5})
	if err != nil {
		t.Fatal(err)
	}
	if res.Hands != 0 || res.Stopped != "fault" || res.Entries[0].Fault.Kind != arena.FaultABI {
		t.Fatalf("a heads-up challenger: %d hands (%s), %+v", res.Hands, res.Stopped, res.Entries[0])
	}
}

// A Go bot built the default way is a heads-up module: a ring refuses it.
func TestDefaultBuildIsHeadsUp(t *testing.T) {
	wasm, err := arena.Build("../testdata/guests/caller")
	if err != nil {
		t.Fatal(err)
	}
	p, err := arena.Compile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	b, err := Seat(p, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer b.Close()
	if f := b.Fault(); f == nil || f.Kind != arena.FaultABI {
		t.Fatalf("a default build at a ring: fault %v", f)
	}
}

// A ring seat's budget gains 100 million fuel at each decision: a bot
// that spends 60 million on every one plays on at a ring seat, and runs
// dry under the arena's default 20 million.
func TestRingSeatFuel(t *testing.T) {
	p := program(t, "steady")
	ring := seats(t, "steady", "steady", "steady", "steady", "steady", "steady")
	res, err := Play(Config{Seed: 3, Players: ring, HandCap: 20})
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range res.Entries {
		if e.Fault != nil {
			t.Fatalf("chair %d at a ring seat: %v", e.Chair, e.Fault)
		}
	}
	lean, err := p.Start(arena.Config{Ring: true, Limits: arena.Limits{StartFuel: StartFuel, StartTimeout: StartTimeout}})
	if err != nil {
		t.Fatal(err)
	}
	defer lean.Close()
	ps := seats(t, "steady", "steady", "steady", "steady", "steady")
	ps = append(ps, lean)
	res, err = Play(Config{Seed: 3, Players: ps, Challenger: 5, HandCap: 20})
	if err != nil {
		t.Fatal(err)
	}
	if f := res.Entries[5].Fault; f == nil || f.Kind != arena.FaultMatchFuel {
		t.Fatalf("at the default fuel: %v", f)
	}
}

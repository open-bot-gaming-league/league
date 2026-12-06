package arena

import (
	"strings"
	"testing"

	"github.com/bytecodealliance/wasmtime-go/v51"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot/abi"
)

// A module of abi.VersionHeadsUp, as a default build of a Go bot is,
// loads heads-up and is sent the heads-up layout, and fails to load at
// a ring. Its act raises to the State's word 12: the seat's Stack in the
// heads-up layout.
func TestHeadsUpModule(t *testing.T) {
	p, err := Compile(watModule(t, 1, 0, "(i64.or (i64.const 0x300000000) (i64.extend_i32_u (i32.load (i32.const 48))))", ""))
	if err != nil {
		t.Fatal(err)
	}
	ring, err := p.Start(Config{Ring: true})
	if err != nil {
		t.Fatal(err)
	}
	defer ring.Close()
	if f := ring.Report().Fault; f == nil || f.Kind != FaultABI || f.Decision != 0 || !strings.Contains(f.Detail, "heads-up") {
		t.Fatalf("a version 1 module at a ring: fault %v", f)
	}
	hu, err := p.Start(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer hu.Close()
	if f := hu.Report().Fault; f != nil {
		t.Fatalf("a version 1 module heads-up: %v", f)
	}
	s := sdk.State{Hand: 1, Seat: sdk.BigBlind, Stack: 4321, OppStack: 4900, InRound: 100, OppInRound: 50,
		Seats: []sdk.SeatState{{Stack: 4900, InRound: 50, Folded: false}, {Stack: 4321, InRound: 100, Folded: false}}, BigBlind: 100}
	if a, err := hu.ask(s); err != nil || a != (sdk.Action{Kind: sdk.Raise, To: 4321}) || hu.Report().Fault != nil {
		t.Fatalf("the version 1 module read %v, %v (fault %v): not the heads-up layout", a, err, hu.Report().Fault)
	}
}

// A default build, heads-up, sees Button and Seats as a native bot at a
// heads-up match does: the seats guest replies with an error where they
// disagree with the rest of the State.
func TestHeadsUpGuestSeesSeats(t *testing.T) {
	b, err := guest(t, "seats").Start(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer b.Close()
	sdk.Match(b, bots.Dove{}, 200, 1)
	if r := b.Report(); r.Fault != nil || r.Decisions == 0 || r.Played != r.Decisions {
		t.Fatalf("%d of %d decisions played, first error %q, fault %v", r.Played, r.Decisions, r.FirstError, r.Fault)
	}
}

// CheckABI stops where Start would for the ABI: a version 1 module is
// refused at a ring and loads heads-up. It reads no further than the
// buffer: a module whose obgl_start traps (a bot that needs data it is not
// given) passes, where Start faults it.
func TestCheckABI(t *testing.T) {
	p, err := Compile(watModule(t, 1, 0, checkReply, ""))
	if err != nil {
		t.Fatal(err)
	}
	if v, f, err := p.CheckABI(true); err != nil || v != 1 || f == nil || f.Kind != FaultABI || !strings.Contains(f.Detail, "heads-up") {
		t.Fatalf("version 1 at a ring: version %d, %v, %v", v, f, err)
	}
	if v, f, err := p.CheckABI(false); err != nil || v != 1 || f != nil {
		t.Fatalf("version 1 heads-up: version %d, %v, %v", v, f, err)
	}
	p2, err := Compile(watModule(t, abi.Version, 0, checkReply, ""))
	if err != nil {
		t.Fatal(err)
	}
	if v, f, err := p2.CheckABI(false); err != nil || v != abi.Version || f != nil {
		t.Fatalf("version %d heads-up: version %d, %v, %v", abi.Version, v, f, err)
	}
	p, err = Compile(watModuleStart(t, "unreachable"))
	if err != nil {
		t.Fatal(err)
	}
	if _, f, err := p.CheckABI(false); err != nil || f != nil {
		t.Fatalf("a trap in obgl_start, checked: %v, %v", f, err)
	}
	b, err := p.Start(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer b.Close()
	if f := b.Report().Fault; f == nil || f.Kind != FaultTrap {
		t.Fatalf("a trap in obgl_start, started: fault %v", f)
	}
}

// watModuleStart is a version 1 module whose obgl_start runs start.
func watModuleStart(t *testing.T, start string) []byte {
	t.Helper()
	wasm, err := wasmtime.Wat2Wasm(`(module
		(memory (export "memory") 2)
		(func (export "_initialize"))
		(func (export "obgl_abi") (result i32) (i32.const 1))
		(func (export "obgl_buffer") (result i32) (i32.const 0))
		(func (export "obgl_start") (result i64) ` + start + `)
		(func (export "obgl_act") (param i32) (result i64) (i64.const 0x100000000)))`)
	if err != nil {
		t.Fatal(err)
	}
	return wasm
}

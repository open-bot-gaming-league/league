package arena

import (
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots"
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

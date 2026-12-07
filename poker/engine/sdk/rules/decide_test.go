package rules

import (
	"math"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func book(t *testing.T, src string) *Book {
	t.Helper()
	b, err := Parse("test.yaml", []byte(src))
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func mixOf(d *Decision) map[string]float64 {
	m := map[string]float64{}
	for _, l := range d.Mix {
		m[l.Name] = math.Round(l.Chance*1000) / 1000
	}
	return m
}

func TestMerge(t *testing.T) {
	// UTG opens to 250, all fold to the BB, who is to act.
	const facing = "r250 f f f f"
	for _, c := range []struct {
		name  string
		rules string
		want  map[string]float64
		lines []string // the trace's rule lines, in order, by their start
	}{
		{"one base", `
  - name: a
    when: {position: BB}
    play: [call 60%, fold]`, map[string]float64{"call": 0.6, "fold": 0.4}, []string{`base     "a"`}},
		{"bases merge by weight (default: the number of conditions)", `
  - name: wide
    when: {position: BB}
    play: call
  - name: narrow
    when: {position: BB, action: open, opener: UTG}
    play: fold`, map[string]float64{"call": 0.25, "fold": 0.75}, []string{`base     "wide"                   w1  25%`, `base     "narrow"                 w3  75%`}},
		{"an explicit weight", `
  - name: wide
    when: {position: BB}
    weight: 3
    play: call
  - name: narrow
    when: {position: BB, action: open}
    play: fold`, map[string]float64{"call": 0.6, "fold": 0.4}, nil},
		{"a modifier multiplies, then the mix is rescaled", `
  - name: a
    when: {position: BB}
    play: [call 50%, raise 3x 25%, fold]
  - name: m
    kind: modifier
    when: {action: open}
    adjust: {raise: x3}`, map[string]float64{"call": 0.333, "raise 3x": 0.5, "fold": 0.167}, []string{`base     "a"`, `modifier "m"`}},
		{"an override replaces bases and modifiers", `
  - name: a
    when: {position: BB}
    play: call
  - name: m
    kind: modifier
    when: {position: BB}
    adjust: {raise: x3}
  - name: o
    kind: override
    when: {opener: UTG}
    play: [raise 3x 50%, fold]`, map[string]float64{"raise 3x": 0.5, "fold": 0.5}, []string{`override "o"`}},
		{"rules that do not hold take no part", `
  - name: a
    when: {position: BB}
    play: call
  - name: b
    when: {position: SB}
    play: fold`, map[string]float64{"call": 1}, []string{`base     "a"`}},
		{"same leaves add", `
  - name: a
    when: {position: BB}
    play: [raise 3x 50%, call]
  - name: b
    when: {action: open}
    play: raise 3x`, map[string]float64{"raise 3x": 0.75, "call": 0.25}, nil},
	} {
		sp := spotAfter(t, facing)
		d := book(t, "rules:"+c.rules).Decide(sp)
		if got := mixOf(d); !sameMix(got, c.want) {
			t.Errorf("%s: mix %v, want %v\n%s", c.name, got, c.want, d)
		}
		lines := strings.Split(d.String(), "\n")
		for i, want := range c.lines {
			if i+1 >= len(lines) || !strings.HasPrefix(strings.TrimSpace(lines[i+1]), want) {
				t.Errorf("%s: trace line %d does not start %q:\n%s", c.name, i+1, want, d)
			}
		}
		if n := len(lines) - 2; c.lines != nil && n != len(c.lines) {
			t.Errorf("%s: %d rule lines, want %d:\n%s", c.name, n, len(c.lines), d)
		}
	}
}

func sameMix(a, b map[string]float64) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if math.Abs(b[k]-v) > 0.0011 {
			return false
		}
	}
	return true
}

func TestFloorPlaysTheOdds(t *testing.T) {
	empty := book(t, "rules:\n  - name: never\n    when: {street: river}\n    play: fold\n")
	// Nothing to call: check.
	d := empty.Decide(spotAfter(t, "r250 f f f f c k"))
	if d.Action.Kind != sdk.Check || !strings.Contains(d.Floor, "nothing to call") {
		t.Errorf("unopened flop: %v, floor %q", d.Action, d.Floor)
	}
	// Facing a bet: call when equity >= price, else fold. 72o has 0.35
	// against a random hand: enough for the BB's price against a min-raise
	// (0.27), not against an open to 25bb (0.46).
	for _, c := range []struct {
		moves string
		want  sdk.Kind
	}{{"r250 f f f f", sdk.Call}, {"r2500 f f f f", sdk.Fold}} {
		sp := withHole(t, spotAfter(t, c.moves), "7c 2d")
		d = empty.Decide(sp)
		if d.Action.Kind != c.want || !strings.Contains(d.Floor, "no rule: equity 0.35") {
			t.Errorf("72o facing %q: %v, floor %q (price %.2f)", c.moves, d.Action, d.Floor, sp.Price)
		}
	}
	want := sdk.Call
	// A modifier still applies to the floor; one that multiplies every
	// action away leaves the floor's play.
	zero := book(t, "rules:\n  - name: z\n    kind: modifier\n    when: {position: BB}\n    adjust: {fold: x0, call: x0}\n")
	if d := zero.Decide(withHole(t, spotAfter(t, "r250 f f f f"), "7c 2d")); d.Action.Kind != want {
		t.Errorf("zeroed floor: %v, want %v\n%s", d.Action, want, d)
	}
}

func TestLegalMapping(t *testing.T) {
	for _, c := range []struct {
		moves, play string
		want        sdk.Action
		note        string
	}{
		{"r250 f f f f c k", "fold", sdk.Action{Kind: sdk.Check}, "fold with a free check: check"},
		{"r250 f f f f", "check", sdk.Action{Kind: sdk.Fold}, "check facing a bet: fold"},
		{"r250 f f f f c k", "call", sdk.Action{Kind: sdk.Check}, "call with nothing to call: check"},
		{"r250 f f f f", "raise 3x", sdk.Action{Kind: sdk.Raise, To: 750}, ""},
		{"r250 f f f f", "raise 2.5bb", sdk.Action{Kind: sdk.Raise, To: 400}, "250 is below the smallest raise: 400"},
		{"r250 f f f f", "raise 500bb", sdk.Action{Kind: sdk.Raise, To: 10000}, "50000 is more than the stack: all-in 10000"},
		{"r250 f f f f", "raise min", sdk.Action{Kind: sdk.Raise, To: 400}, ""},
		{"r250 f f f f", "allin", sdk.Action{Kind: sdk.Raise, To: 10000}, ""},
		// Pot 400 + 150 to call: a pot-sized raise adds 550 after calling 250.
		{"r250 f f f f", "raise pot", sdk.Action{Kind: sdk.Raise, To: 800}, ""},
		// UTG and HJ limp; CO raises 3bb + 1bb per limper.
		{"c c", "raise 3bb +1bb/limper", sdk.Action{Kind: sdk.Raise, To: 500}, ""},
		// UTG opens 250, HJ calls; CO squeezes 3x + 1x per caller.
		{"r250 c", "raise 3x +1x/caller", sdk.Action{Kind: sdk.Raise, To: 1000}, ""},
	} {
		b := book(t, "rules:\n  - name: r\n    play: "+c.play+"\n")
		d := b.Decide(spotAfter(t, c.moves))
		if d.Action != c.want || d.Note != c.note {
			t.Errorf("%q after %q: %v (%q), want %v (%q)", c.play, c.moves, d.Action, d.Note, c.want, c.note)
		}
	}
}

func TestSizeModifier(t *testing.T) {
	b := book(t, "rules:\n  - name: r\n    play: raise 3x\n  - name: m\n    kind: modifier\n    adjust: {size: x2}\n")
	// The BB (100 in) facing 250: 3x is to 750, 500 over the call to 250;
	// doubled, 1000 over it: to 1250.
	d := b.Decide(spotAfter(t, "r250 f f f f"))
	if d.Action != (sdk.Action{Kind: sdk.Raise, To: 1250}) || !strings.Contains(d.Note, "size x2") {
		t.Errorf("%v (%q), want raise to 1250 with the size noted", d.Action, d.Note)
	}
}

// withHole is sp with the hero holding other cards.
func withHole(t *testing.T, sp *Spot, hole string) *Spot {
	t.Helper()
	s := sp.State
	s.Hole = holeCards(t, hole)
	return NewSpot(s, sp.Book, sp.Stats)
}

package session

import (
	"encoding/json"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The sums are exact: the sum of squares passes what an int64 holds.
func TestTallyIsExact(t *testing.T) {
	var y tally
	for _, n := range []int{3_000_000_000, -3_000_000_000, 3_000_000_000, 5} {
		y.add(n)
	}
	s := y.sums(Entry{Bought: 40000, Rebuys: 1})
	want := new(big.Int).Mul(big.NewInt(3_000_000_000), big.NewInt(3_000_000_000))
	want.Mul(want, big.NewInt(3)).Add(want, big.NewInt(25))
	if s.SumSq != want.String() || s.Net != 3_000_000_005 || s.Hands != 4 || s.MaxUp != 3_000_000_005 || s.MaxDown != 0 {
		t.Fatalf("%+v, sumsq want %s", s, want)
	}
}

// From the hand log alone: each line's chips add up, and summing a seat's
// hands gives every entry's net in the table's result, rebuys and chips
// moved off the table and all, without playing the table again; each
// seat's off is its entry's.
func TestHandLogNeedsNoRerun(t *testing.T) {
	var lines []HandLine
	names := func(e int) string { return fmt.Sprintf("p%d", e) }
	ps := six(Random{})
	ps[2] = &dies{name: "d", at: 300} // stands up: its chair's later hands are another entry's
	r := &replacements{bots: []sdk.Bot{Random{}}}
	res, err := Play(Config{Seed: 7, Players: ps, Replace: r.next, HandCap: 1500,
		OnHand: func(r HandRecord) { lines = append(lines, handLine("s", 3, r, names)) }})
	if err != nil {
		t.Fatal(err)
	}
	net, off := make([]int, len(res.Entries)), make([]int, len(res.Entries))
	showdowns := 0
	for i, l := range lines {
		b, _ := json.Marshal(l)
		var back HandLine
		if err := json.Unmarshal(b, &back); err != nil || !reflect.DeepEqual(back, l) {
			t.Fatalf("hand %d does not round-trip: %v", l.Hand, err)
		}
		if l.V != Version || l.Session != "s" || l.Table != 3 || l.Hand != i+1 || len(l.Seats) != 6 || len(l.Board) > 5 {
			t.Fatalf("line %d: %+v", i, l)
		}
		put, start, stack, inPots := 0, 0, 0, 0
		for _, s := range l.Seats {
			if s.Stack != s.Start-s.Put+s.Won || len(s.Cards) != 2 || s.Name != names(s.Entry) {
				t.Fatalf("hand %d seat %+v", l.Hand, s)
			}
			put, start, stack = put+s.Put, start+s.Start, stack+s.Stack
			net[s.Entry] += s.Stack - s.Start
			off[s.Entry] = s.Off
		}
		for _, x := range l.Blinds {
			inPots += x.Amount
		}
		for _, e := range l.Events {
			inPots += e.Cost
		}
		pots := 0
		for _, p := range l.Pots {
			pots += p.Amount
		}
		if l.Returned != nil {
			pots += l.Returned.Amount
		}
		if start != stack || inPots != put || pots != put {
			t.Fatalf("hand %d: start %d stack %d, put %d by actions %d, pots %d", l.Hand, start, stack, put, inPots, pots)
		}
		if l.Showdown {
			showdowns++
		}
	}
	if len(lines) != res.Hands || showdowns == 0 {
		t.Fatalf("%d lines for %d hands, %d showdowns", len(lines), res.Hands, showdowns)
	}
	rebuys, moved := 0, 0
	for e, x := range res.Entries {
		if net[e] != x.Net || off[e] != x.Off {
			t.Errorf("entry %d: the log sums to %d with %d off, the table says %d with %d", e, net[e], off[e], x.Net, x.Off)
		}
		rebuys += x.Rebuys
		moved += x.Off
	}
	if rebuys == 0 || moved == 0 || len(res.Entries) != 7 {
		t.Fatalf("%d rebuys, %d chips moved off, %d entries: the test does not see them", rebuys, moved, len(res.Entries))
	}
}

// A record replaces the last whole; hands append; nothing half-written
// is left.
func TestDirSink(t *testing.T) {
	d := Dir(t.TempDir())
	ch, pool := testPool()
	p, _ := NewPlan("s", 1, 2, ch, pool)
	if err := d.Plan(p); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(filepath.Join(string(d), "plan.json")); string(b) != string(p.JSON()) {
		t.Fatal("plan.json is not the plan's JSON")
	}
	for seq := 1; seq <= 3; seq++ {
		if err := d.Hands(1, []HandLine{{V: 1, Table: 1, Hand: seq}}); err != nil {
			t.Fatal(err)
		}
		if err := d.Record(TableRecord{V: 1, Table: 1, Seq: seq, Hands: seq}); err != nil {
			t.Fatal(err)
		}
	}
	var r TableRecord
	b, _ := os.ReadFile(filepath.Join(string(d), "tables", "1.json"))
	if err := json.Unmarshal(b, &r); err != nil || r.Seq != 3 {
		t.Fatalf("record %s: %v", b, err)
	}
	b, _ = os.ReadFile(filepath.Join(string(d), "hands", "1.jsonl"))
	if want := "{\"v\":1,\"session\":\"\",\"table\":1,\"hand\":1,"; len(b) == 0 || string(b[:len(want)]) != want {
		t.Fatalf("hands %s", b)
	}
	if n := len(splitLines(b)); n != 3 {
		t.Fatalf("%d hand lines", n)
	}
	left, _ := filepath.Glob(filepath.Join(string(d), "*", "*.tmp"))
	if len(left) != 0 {
		t.Fatal(left)
	}
}

// A directory holds one session: Plan refuses a used one, or one with
// anything else in it, and leaves its files as they were; a directory not
// there yet is made.
func TestDirHoldsOneSession(t *testing.T) {
	ch, pool := testPool()
	p, _ := NewPlan("s", 1, 2, ch, pool)
	q, _ := NewPlan("s", 2, 2, ch, pool)
	d := Dir(filepath.Join(t.TempDir(), "new", "s"))
	if err := d.Plan(p); err != nil {
		t.Fatal(err)
	}
	if err := d.Hands(0, []HandLine{{V: 1, Hand: 1}}); err != nil {
		t.Fatal(err)
	}
	read := func(name string) string {
		b, err := os.ReadFile(filepath.Join(string(d), name))
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	plan, hands := read("plan.json"), read("hands/0.jsonl")
	if err := d.Plan(q); err == nil {
		t.Fatal("a used directory took a second plan")
	}
	if read("plan.json") != plan || read("hands/0.jsonl") != hands {
		t.Fatal("refusing changed the first session's files")
	}
	other := t.TempDir()
	if err := os.WriteFile(filepath.Join(other, "notes"), nil, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := Dir(other).Plan(p); err == nil {
		t.Fatal("a directory with a file in it took a plan")
	}
	if err := Dir(t.TempDir()).Plan(p); err != nil {
		t.Fatalf("an empty directory: %v", err)
	}
}

// Sessions starting into one empty directory at once: exactly one gets it,
// even when all of them have found it empty before any claims it.
func TestDirClaimIsAtomic(t *testing.T) {
	ch, pool := testPool()
	p, _ := NewPlan("s", 1, 2, ch, pool)
	defer func(f func()) { planChecked = f }(planChecked)
	for round := 0; round < 20; round++ {
		d := Dir(t.TempDir())
		var wg, checked sync.WaitGroup
		errs := make([]error, 8)
		checked.Add(len(errs))
		planChecked = func() { checked.Done(); checked.Wait() }
		for i := range errs {
			wg.Add(1)
			go func() {
				defer wg.Done()
				errs[i] = d.Plan(p)
			}()
		}
		wg.Wait()
		won := 0
		for _, err := range errs {
			if err == nil {
				won++
			}
		}
		if won != 1 {
			t.Fatalf("round %d: %d of %d plans took one directory", round, won, len(errs))
		}
	}
}

func splitLines(b []byte) [][]byte {
	var out [][]byte
	for len(b) > 0 {
		i := 0
		for i < len(b) && b[i] != '\n' {
			i++
		}
		out = append(out, b[:i])
		b = b[min(i+1, len(b)):]
	}
	return out
}

// A table record's entry carries its chips off the table, counted in its
// net, as the table's Entry has them.
func TestEntryRecordCarriesOff(t *testing.T) {
	r := &runner{seated: []Entrant{{Name: "a"}}}
	x := r.entry(0, Entry{Chair: 2, Stack: Cap, Off: 1234, Bought: BuyIn, Net: Cap + 1234 - BuyIn}, false)
	b, _ := json.Marshal(x)
	var back map[string]any
	json.Unmarshal(b, &back)
	if x.Off != 1234 || back["off"] != 1234.0 || back["net"] != float64(Cap+1234-BuyIn) {
		t.Fatalf("%s", b)
	}
	x = r.entry(0, Entry{Stack: BuyIn, Bought: BuyIn}, false)
	if b, _ := json.Marshal(x); !strings.Contains(string(b), `"off":0`) {
		t.Fatalf("no off when none moved: %s", b)
	}
}

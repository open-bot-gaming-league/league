package session

import (
	"encoding/json"
	"io/fs"
	"strings"
	"testing"
	"testing/fstest"
)

func testPool() (Entrant, []Entrant) {
	ch := Entrant{Name: "Mine", Module: "c0"}
	return ch, []Entrant{{Name: "Badger", Module: "b1"}, {Name: "Jaguar", Module: "b2"}, {Name: "Orca", Module: "b3", Data: "d3"}}
}

func TestPlanDrawsEachTable(t *testing.T) {
	ch, pool := testPool()
	p, err := NewPlan("s1", 42, 3, ch, pool)
	if err != nil {
		t.Fatal(err)
	}
	if p.HandCap != 33334 || p.Tables != 3 || len(p.Table) != 3 || p.Runner == "" {
		t.Fatalf("hand cap %d, tables %d/%d, runner %q", p.HandCap, p.Tables, len(p.Table), p.Runner)
	}
	if p.Limits.FuelPerDecision != FuelPerDecision || p.Limits.DecisionFuel != 1_000_000_000 || p.Limits.StartFuel != StartFuel {
		t.Errorf("limits %+v", p.Limits)
	}
	for i, tp := range p.Table {
		if tp.Table != i || tp.Seed != TableSeed(42, i) || len(tp.Seats) != Seats {
			t.Fatalf("table %d: %+v", i, tp)
		}
		n := 0
		for _, e := range tp.Seats {
			if e < 0 {
				n++
			} else if e >= len(pool) {
				t.Fatalf("table %d seats pool entrant %d", i, e)
			}
		}
		if n != 1 || tp.Seats[tp.Challenger()] != -1 {
			t.Fatalf("table %d: %d challengers", i, n)
		}
	}
	again, _ := NewPlan("s1", 42, 3, ch, pool)
	other, _ := NewPlan("s1", 43, 3, ch, pool)
	if string(again.JSON()) != string(p.JSON()) || string(other.JSON()) == string(p.JSON()) {
		t.Fatal("the plan is not a function of its seed")
	}
}

// Over many tables the challenger sits in every chair and every pool
// entrant is drawn, each about as often; with a pool of one, it fills all
// five defenders' chairs.
func TestPlanDrawsAreSpread(t *testing.T) {
	ch, pool := testPool()
	p, err := NewPlan("s", 7, 600, ch, pool)
	if err != nil {
		t.Fatal(err)
	}
	chairs, drawn := make([]int, Seats), make([]int, len(pool))
	for _, tp := range p.Table {
		chairs[tp.Challenger()]++
		for _, e := range tp.Seats {
			if e >= 0 {
				drawn[e]++
			}
		}
	}
	for c, n := range chairs {
		if n < 60 || n > 140 { // 100 expected
			t.Errorf("challenger in chair %d at %d of 600 tables", c, n)
		}
	}
	for e, n := range drawn {
		if n < 850 || n > 1150 { // 1000 expected
			t.Errorf("%s drawn %d times of 3000", pool[e].Name, n)
		}
	}
	one, _ := NewPlan("s", 7, 2, ch, pool[:1])
	for _, tp := range one.Table {
		for c, e := range tp.Seats {
			if c != tp.Challenger() && e != 0 {
				t.Fatalf("pool of one: %v", tp.Seats)
			}
		}
	}
}

func TestPlanRefusals(t *testing.T) {
	ch, pool := testPool()
	for name, f := range map[string]func() (Plan, error){
		"no tables":     func() (Plan, error) { return NewPlan("s", 1, 0, ch, pool) },
		"empty pool":    func() (Plan, error) { return NewPlan("s", 1, 1, ch, nil) },
		"same name":     func() (Plan, error) { return NewPlan("s", 1, 1, Entrant{Name: "Orca", Module: "x"}, pool) },
		"no module sha": func() (Plan, error) { return NewPlan("s", 1, 1, Entrant{Name: "X"}, pool) },
		"no name":       func() (Plan, error) { return NewPlan("s", 1, 1, ch, []Entrant{{Module: "y"}}) },
	} {
		if _, err := f(); err == nil {
			t.Errorf("%s: no error", name)
		}
	}
}

// The plan's JSON carries seeds as decimal strings and reads back as the
// same plan; its SHA is the SHA-256 of exactly those bytes.
func TestPlanJSON(t *testing.T) {
	ch, pool := testPool()
	p, _ := NewPlan("s", 1<<63+5, 2, ch, pool)
	b := p.JSON()
	if !strings.Contains(string(b), `"seed": "9223372036854775813"`) || !strings.Contains(string(b), `"hand_cap": 50000`) {
		t.Fatalf("plan json:\n%s", b)
	}
	var back Plan
	if err := json.Unmarshal(b, &back); err != nil || string(back.JSON()) != string(b) {
		t.Fatalf("round trip: %v", err)
	}
	if p.SHA() != hexSHA(b) || len(p.SHA()) != 64 {
		t.Fatal("plan sha")
	}
	// The owner is in the plan, and so in its sha; a plan without one says nothing.
	if strings.Contains(string(b), "owner") {
		t.Fatal("an empty owner written")
	}
	sha := p.SHA()
	p.Owner = "github:1001"
	if !strings.Contains(string(p.JSON()), `"owner": "github:1001"`) || p.SHA() == sha {
		t.Fatalf("owner: %s", p.JSON())
	}
}

func TestDataSHA(t *testing.T) {
	a := fstest.MapFS{"w/b.bin": {Data: []byte("bb")}, "a.txt": {Data: []byte("a")}}
	sum := func(f fstest.MapFS) string {
		s, err := DataSHA(f)
		if err != nil {
			t.Fatal(err)
		}
		return s
	}
	base := sum(a)
	if sum(fstest.MapFS{"a.txt": {Data: []byte("a")}, "w/b.bin": {Data: []byte("bb")}}) != base {
		t.Fatal("same files, another sha")
	}
	for name, f := range map[string]fstest.MapFS{
		"a byte":   {"w/b.bin": {Data: []byte("bc")}, "a.txt": {Data: []byte("a")}},
		"a name":   {"w/c.bin": {Data: []byte("bb")}, "a.txt": {Data: []byte("a")}},
		"a split":  {"w/b.bin": {Data: []byte("b")}, "a.txt": {Data: []byte("ab")}},
		"one less": {"w/b.bin": {Data: []byte("bb")}},
	} {
		if sum(f) == base {
			t.Errorf("%s changed, same sha", name)
		}
	}
	// A link (or any other entry that isn't a file or a folder) is refused,
	// not left out of the sha.
	if _, err := DataSHA(fstest.MapFS{"a.txt": {Data: []byte("a")}, "l": {Data: []byte("a.txt"), Mode: fs.ModeSymlink}}); err == nil {
		t.Fatal("a link was hashed past")
	}
}

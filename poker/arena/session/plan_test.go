package session

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"reflect"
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

// With a bot in the pool for every defender's chair, a table's defenders
// are all different, and each bot is drawn about as often: a pool of
// exactly five seats all five at every table, and a pool of six leaves one
// out of each.
func TestPlanDefendersAreDistinct(t *testing.T) {
	ch := Entrant{Name: "Mine", Module: "c0"}
	for _, n := range []int{Seats - 1, Seats, 9} {
		var pool []Entrant
		for i := range n {
			pool = append(pool, Entrant{Name: fmt.Sprintf("Fish%d", i), Module: fmt.Sprintf("m%d", i)})
		}
		p, err := NewPlan("s", 11, 600, ch, pool)
		if err != nil {
			t.Fatal(err)
		}
		drawn := make([]int, n)
		for _, tp := range p.Table {
			seen := map[int]bool{}
			for _, e := range tp.Seats {
				if e < 0 {
					continue
				}
				if seen[e] {
					t.Fatalf("pool of %d, table %d: %s twice in %v", n, tp.Table, pool[e].Name, tp.Seats)
				}
				seen[e] = true
				drawn[e]++
			}
			if n == Seats-1 && len(seen) != n {
				t.Fatalf("pool of %d, table %d seats %d of them: %v", n, tp.Table, len(seen), tp.Seats)
			}
		}
		want := 600 * (Seats - 1) / n
		for e, k := range drawn {
			if k < want*85/100 || k > want*115/100 {
				t.Errorf("pool of %d: %s drawn %d times, %d expected", n, pool[e].Name, k, want)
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

// pinnedDataSHA is DataSHA of {a.txt: "a", w/b.bin: "bb"}.
const pinnedDataSHA = "dfad5795336da9726f4f86fd7294eb5eb4115d171610951513ef2714e9a691c1"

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
	// The manifest from the files' sizes and shas gives the same sha, and
	// this one (mcp/session_queue.py's data_sha pins it too).
	m := ManifestSHA([]DataFile{
		{"w/b.bin", 2, hexSHA([]byte("bb"))},
		{"a.txt", 1, hexSHA([]byte("a"))},
	})
	if m != base || base != pinnedDataSHA {
		t.Fatalf("manifest %s, files %s, pinned %s", m, base, pinnedDataSHA)
	}
	// A link (or any other entry that isn't a file or a folder) is refused,
	// not left out of the sha.
	if _, err := DataSHA(fstest.MapFS{"a.txt": {Data: []byte("a")}, "l": {Data: []byte("a.txt"), Mode: fs.ModeSymlink}}); err == nil {
		t.Fatal("a link was hashed past")
	}
}

// Check refuses a plan that cannot be played as it says, however it was
// made: a hand-written plan cannot seat a bot above the seat limit, change
// that limit, or seat an entrant the pool does not have.
func TestPlanCheck(t *testing.T) {
	ch, pool := testPool()
	good, err := NewPlan("s1", 42, 2, ch, pool)
	if err != nil {
		t.Fatal(err)
	}
	limit := SeatMemory()
	for name, tc := range map[string]struct {
		edit func(p *Plan)
		want string // "" is a plan Check takes
	}{
		"as drawn":                 {func(p *Plan) {}, ""},
		"a defender at the limit":  {func(p *Plan) { p.Pool[0].Memory = limit }, ""},
		"a defender above it":      {func(p *Plan) { p.Pool[1].Memory = limit + 1 }, "Jaguar's memory"},
		"memory and data at it":    {func(p *Plan) { p.Pool[0].Memory, p.Pool[0].DataBytes = limit-(300<<20), 300<<20 }, ""},
		"memory and data above it": {func(p *Plan) { p.Pool[1].Memory, p.Pool[1].DataBytes = limit-(300<<20)+1, 300<<20 }, "Jaguar's memory and data"},
		"data that fills the seat": {func(p *Plan) { p.Challenger.Memory, p.Challenger.DataBytes = 0, limit }, "Mine's memory and data"},
		"the challenger above it":  {func(p *Plan) { p.Challenger.Memory = limit + 1 }, "Mine's memory"},
		"a raised limit":           {func(p *Plan) { p.Limits.MemoryBytes = 2 * limit; p.Pool[0].Memory = 2 * limit }, "seat memory limit"},
		"a lowered limit":          {func(p *Plan) { p.Limits.MemoryBytes = limit / 2 }, "seat memory limit"},
		"too few tables":           {func(p *Plan) { p.Table = p.Table[:1] }, "tables of"},
		"no tables: an open plan":  {func(p *Plan) { p.Tables, p.Table = 0, nil }, ""},
		"a count below 0":          {func(p *Plan) { p.Tables, p.Table = -1, nil }, "tables of"},
		"no pool":                  {func(p *Plan) { p.Pool = nil }, "pool is empty"},
		"a table numbered twice":   {func(p *Plan) { p.Table[1].Table = 0 }, "numbered 0"},
		"a table numbered past X":  {func(p *Plan) { p.Table[1].Table = 2 }, "numbered 2"},
		"tables out of order":      {func(p *Plan) { p.Table[0], p.Table[1] = p.Table[1], p.Table[0] }, "numbered 1"},
		"a short table":            {func(p *Plan) { p.Table[1].Seats = p.Table[1].Seats[:Seats-1] }, "chairs"},
		"a chair past the pool":    {func(p *Plan) { p.Table[0].Seats[(p.Table[0].Challenger()+1)%Seats] = len(p.Pool) }, "of a pool of"},
		"a chair below -1":         {func(p *Plan) { p.Table[0].Seats[(p.Table[0].Challenger()+1)%Seats] = -2 }, "of a pool of"},
		"two challengers":          {func(p *Plan) { p.Table[1].Seats[(p.Table[1].Challenger()+1)%Seats] = -1 }, "challenger 2 times"},
		"no challenger":            {func(p *Plan) { p.Table[1].Seats[p.Table[1].Challenger()] = 0 }, "challenger 0 times"},
		"an entrant with no name":  {func(p *Plan) { p.Pool[2].Name = "" }, "needs a name"},
		"two entrants of one name": {func(p *Plan) { p.Pool[2].Name = "Mine" }, "two entrants"},
	} {
		var p Plan
		if err := json.Unmarshal(good.JSON(), &p); err != nil { // a copy: edits must not reach good
			t.Fatal(err)
		}
		tc.edit(&p)
		err := p.Check()
		if tc.want == "" && err != nil || tc.want != "" && (err == nil || !strings.Contains(err.Error(), tc.want)) {
			t.Errorf("%s: %v, want %q", name, err, tc.want)
		}
	}
	ch.Memory = limit + 1
	if _, err := NewPlan("s1", 42, 2, ch, pool); err == nil || !strings.Contains(err.Error(), "Mine's memory") {
		t.Fatalf("NewPlan drew a plan with the challenger above the limit: %v", err)
	}
}

// NewPlan draws its tables with DrawTable and draws them as it did before
// DrawTable existed: these are the shas of the tables' JSON from the
// code before it (so every plan made then is the same plan now).
func TestNewPlanTablesAreUnchanged(t *testing.T) {
	ch, pool := testPool()
	for x, want := range map[int]string{
		8:   "105d635f882b6e36fe37d83ede02244f60dd24eb9115d2c1b60b599692950462",
		600: "be2fa31609edd2448dc4dfb0dbfbbdf988a5a8e247145446b4ea75dd9bb9b8a7",
	} {
		p, err := NewPlan("s", 42, x, ch, pool)
		if err != nil {
			t.Fatal(err)
		}
		b, _ := json.Marshal(p.Table)
		if s := sha256.Sum256(b); hex.EncodeToString(s[:]) != want {
			t.Errorf("%d tables: the tables drawn have changed", x)
		}
	}
	// A pool of six is drawn without repeats; these are from the code
	// before DrawTable, which drew that way in NewPlan.
	var six []Entrant
	for i := range 6 {
		six = append(six, Entrant{Name: fmt.Sprintf("Fish%d", i), Module: fmt.Sprintf("m%d", i)})
	}
	for x, want := range map[int]string{
		8:   "d77fbdc8640de5286620cfa540e4be74e20730f6c914f54abc548b625ad7e0d0",
		600: "f88abce58c217c47321511f0ea39925ddc8d3d8faf1bc848a878ab581d609661",
	} {
		p, err := NewPlan("s", 42, x, ch, six)
		if err != nil {
			t.Fatal(err)
		}
		b, _ := json.Marshal(p.Table)
		if s := sha256.Sum256(b); hex.EncodeToString(s[:]) != want {
			t.Errorf("%d tables of a pool of six: the tables drawn have changed", x)
		}
	}
}

// An open plan has no tables, no hand cap and no minute; any table number
// is drawn the same whenever it is drawn, as a fixed plan's would be.
func TestOpenPlan(t *testing.T) {
	ch, pool := testPool()
	p, err := OpenPlan("s", 42, ch, pool, 0)
	if err != nil {
		t.Fatal(err)
	}
	if p.Tables != 0 || p.Table != nil || p.HandCap != 0 || p.Seconds != 0 || p.Grace != 0 || p.Setup != SetupSeconds {
		t.Fatalf("%+v", p)
	}
	fixed, _ := NewPlan("s", 42, 8, ch, pool)
	for tn := range 8 {
		if d := DrawTable(42, tn, len(pool)); !reflect.DeepEqual(d, fixed.Table[tn]) {
			t.Fatalf("table %d: %+v, the fixed plan's %+v", tn, d, fixed.Table[tn])
		}
	}
	for _, tn := range []int{8, 1000, 1 << 30} {
		if err := p.checkTable(DrawTable(42, tn, len(pool))); err != nil {
			t.Fatalf("table %d: %v", tn, err)
		}
	}
	for _, tn := range []int{8, 1000, 1 << 30} { // a pool of five: every table seats all five, late tables too
		seen := map[int]bool{}
		for _, e := range DrawTable(42, tn, Seats-1).Seats {
			seen[e] = true
		}
		if len(seen) != Seats {
			t.Fatalf("table %d of a pool of five seats %d different entrants", tn, len(seen))
		}
	}
	if _, err := OpenPlan("s", 42, ch, nil, 0); err == nil {
		t.Error("an open plan with no pool")
	}
	p.Table = fixed.Table[:1]
	if err := p.Check(); err == nil {
		t.Error("an open plan with a table in it")
	}
}

// leaguePool is the challenger and a pool of n coaches' versions then the
// five house fish.
func leaguePool(n int) (Entrant, []Entrant) {
	pool := []Entrant{}
	for i := range n {
		pool = append(pool, Entrant{Name: fmt.Sprintf("v%d", i), Module: fmt.Sprintf("m%d", i), Account: fmt.Sprintf("github:%d", i), Version: 1})
	}
	for _, f := range []string{"Bass", "Piranha", "Sturgeon", "Archerfish", "Stickleback"} {
		pool = append(pool, Entrant{Name: f, Module: "h" + f})
	}
	return Entrant{Name: "Mine", Module: "c0"}, pool
}

func TestDrawLeagueSeatsTheLeagueFirstAndFillsFromTheFish(t *testing.T) {
	for _, n := range []int{0, 1, 2, 5, 7} {
		ch, pool := leaguePool(n)
		p, err := OpenPlan("s", 42, ch, pool, n)
		if err != nil {
			t.Fatalf("league %d: %v", n, err)
		}
		league := map[int]int{}
		for tn := range 400 {
			tp := p.Draw(tn)
			if err := p.checkTable(tp); err != nil {
				t.Fatalf("league %d, table %d: %v", n, tn, err)
			}
			seen, coaches := map[int]bool{}, 0
			for _, e := range tp.Seats {
				if e == -1 {
					continue
				}
				if seen[e] {
					t.Fatalf("league %d, table %d seats %d twice: %v", n, tn, e, tp.Seats)
				}
				seen[e] = true
				if e < n {
					coaches++
					league[e]++
				}
			}
			if len(seen) != Seats-1 || coaches != min(n, Seats-1) {
				t.Fatalf("league %d, table %d: %d defenders, %d of the league: %v", n, tn, len(seen), coaches, tp.Seats)
			}
			if n == 0 && !reflect.DeepEqual(tp, DrawTable(42, tn, len(pool))) {
				t.Fatalf("no league: table %d is not DrawTable's", tn)
			}
			if !reflect.DeepEqual(tp, p.Draw(tn)) {
				t.Fatalf("league %d: table %d drawn twice differs", n, tn)
			}
		}
		for e := range n { // more than five: each sits at some tables, none at all of them
			if c := league[e]; c == 0 || n > Seats-1 && c == 400 {
				t.Errorf("league %d: version %d sat at %d of 400 tables", n, e, c)
			}
		}
	}
}

func TestDrawLeagueSeatsTheChallengerAsDrawTableDoes(t *testing.T) {
	ch, pool := leaguePool(2)
	p, _ := OpenPlan("s", 7, ch, pool, 2)
	for tn := range 50 {
		if a, b := p.Draw(tn).Challenger(), DrawTable(7, tn, len(pool)).Challenger(); a != b {
			t.Fatalf("table %d: challenger in chair %d, DrawTable's %d", tn, a, b)
		}
	}
}

func TestAPlanRefusesALeagueItCanNotSeat(t *testing.T) {
	ch, pool := leaguePool(2)
	for name, p := range map[string]func() (Plan, error){
		"short fill":        func() (Plan, error) { return OpenPlan("s", 1, ch, pool[:5], 2) }, // 2 + 3 fish: 3 chairs to fill, 3 there: fine
		"too short fill":    func() (Plan, error) { return OpenPlan("s", 1, ch, pool[:4], 2) },
		"league past pool":  func() (Plan, error) { return OpenPlan("s", 1, ch, pool, len(pool)+1) },
		"fish with account": func() (Plan, error) { return OpenPlan("s", 1, ch, pool, 1) },
		"coach with none":   func() (Plan, error) { return OpenPlan("s", 1, ch, pool, 3) },
		"negative":          func() (Plan, error) { return OpenPlan("s", 1, ch, pool, -1) },
		"owner's own": func() (Plan, error) {
			p, err := OpenPlan("s", 1, ch, pool, 2)
			p.Owner = pool[0].Account
			return p, errors.Join(err, p.Check())
		},
		"fixed, with a league": func() (Plan, error) {
			p, err := OpenPlan("s", 1, ch, pool, 2)
			p.Tables, p.Table = 1, []TablePlan{p.Draw(0)}
			return p, errors.Join(err, p.Check())
		},
		"one coach, 3 fish": func() (Plan, error) { // two versions of one coach sit as one: 4 chairs to fill, 3 there
			same := append([]Entrant{}, pool[:5]...)
			same[1].Account = same[0].Account
			return OpenPlan("s", 1, ch, same, 2)
		},
	} {
		_, err := p()
		if (err == nil) != (name == "short fill") {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestAPlanWithNoLeagueEncodesAsBefore(t *testing.T) {
	ch, pool := testPool()
	p, _ := OpenPlan("s", 42, ch, pool, 0)
	if j := string(p.JSON()); strings.Contains(j, "league") || strings.Contains(j, "account") || strings.Contains(j, `"version"`) {
		t.Fatalf("a plan with no league names one: %s", j)
	}
}

// The rule: no two bots of one coach at a session's table. One coach with
// ten versions and two with one each: at every table each coach sits at
// most once (so all three sit, with two fish), the flooder with each of
// its versions about as often as any other, and more often than the two
// single versions are drawn first.
func TestDrawLeagueSeatsOneVersionACoach(t *testing.T) {
	var pool []Entrant
	for i := range 10 {
		pool = append(pool, Entrant{Name: fmt.Sprintf("flood v%d", i+1), Module: fmt.Sprintf("f%d", i), Account: "github:9", Version: i + 1})
	}
	pool = append(pool, Entrant{Name: "a v1", Module: "a", Account: "github:2", Version: 1},
		Entrant{Name: "b v1", Module: "b", Account: "github:3", Version: 1})
	_, fish := leaguePool(0)
	pool = append(pool, fish...)
	p, err := OpenPlan("s", 11, Entrant{Name: "Mine", Module: "c0"}, pool, 12)
	if err != nil {
		t.Fatal(err)
	}
	versions := map[int]int{}
	for tn := range 2000 {
		tp := p.Draw(tn)
		coaches, fishes := map[string]int{}, 0
		for _, e := range tp.Seats {
			switch {
			case e < 0:
			case e < 12:
				coaches[pool[e].Account]++
				versions[e]++
			default:
				fishes++
			}
		}
		if len(coaches) != 3 || coaches["github:9"] != 1 || coaches["github:2"] != 1 || coaches["github:3"] != 1 || fishes != 2 {
			t.Fatalf("table %d seats %v and %d fish: %v", tn, coaches, fishes, tp.Seats)
		}
	}
	for v := range 10 { // each of the flooder's ten: about a tenth of the tables
		if versions[v] < 120 || versions[v] > 290 {
			t.Errorf("flood v%d sat at %d of 2000 tables", v+1, versions[v])
		}
	}
}

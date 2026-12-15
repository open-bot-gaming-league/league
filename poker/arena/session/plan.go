package session

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"slices"
	"strings"
)

// A session's shape: X tables of Seats, each playing to its share of
// SessionHands or for TableSeconds of play from its hand 2, whichever
// comes first. Hand 1 and the loads come out of SetupSeconds;
// GraceSeconds more is the session's backstop for a table that runs over.
const (
	Seats        = 6
	SessionHands = 100_000
	SetupSeconds = 10
	TableSeconds = 60
	GraceSeconds = 10
)

// Entrant is a bot a session can seat: its name and what its code and
// data are.
type Entrant struct {
	Name   string `json:"name"`
	Module string `json:"module_sha"`         // SHA-256 of its wasm module, hex
	Data   string `json:"data_sha,omitempty"` // DataSHA of its data, if it has any
	// Memory is its seats' wasm memory limit in this session, bytes (0:
	// all its seats hold): what the session reserves for it (Reserve). A
	// seat that grows past it has a memory fault.
	Memory uint64 `json:"memory_bytes,omitempty"`
	// DataBytes is its data's size. A seat holds its memory and its data
	// together, the plan's limits.memory_bytes in all (SeatMemory).
	DataBytes uint64 `json:"data_bytes,omitempty"`
	// Account and Version name a coach's version that defends (a
	// pool of coaches' versions, Plan.League): the account it is of and its version
	// number. A house bot has neither.
	Account string `json:"account,omitempty"`
	Version int    `json:"version,omitempty"`
}

// Plan is a session as promised before any table starts: what each table
// will seat, under which limits and seeds. The records say what happened.
type Plan struct {
	Session    string     `json:"session"`
	Owner      string     `json:"owner,omitempty"` // the account the session is for, as the league names it
	Seed       uint64     `json:"seed,string"`     // a decimal string: JSON numbers do not hold every uint64
	Runner     string     `json:"runner"`          // the runner's source revision (RunnerVersion)
	Tables     int        `json:"tables"`          // X; 0 for an open plan (OpenPlan)
	HandCap    int        `json:"hand_cap"`        // each table's: SessionHands / X, rounded up; 0: none
	Setup      int        `json:"setup_s"`
	Seconds    int        `json:"table_s"` // of play from each table's hand 2; 0: no minute, and no deadline of the plan's own
	Grace      int        `json:"grace_s"`
	Limits     PlanLimits `json:"limits"`
	Challenger Entrant    `json:"challenger"`
	Pool       []Entrant  `json:"pool"`
	// League is how many of the pool, from its start, are coaches'
	// versions (the pool of coaches' versions); the rest fill the chairs they leave
	// (Draw). 0: the pool is all house bots, drawn as DrawTable draws.
	League int         `json:"league,omitempty"`
	Table  []TablePlan `json:"table"`
}

// TablePlan is one table: its seed (TableSeed) and who sits where.
type TablePlan struct {
	Table int    `json:"table"` // from 0
	Seed  uint64 `json:"seed,string"`
	// Seats is each chair's entrant: an index into the plan's pool, or -1
	// for the challenger. A pool entrant may sit in more than one chair
	// when the pool has fewer bots than defenders' chairs (DrawTable).
	Seats []int `json:"seats"`
}

// PlanLimits are a ring seat's arena limits (Limits, filled in).
type PlanLimits struct {
	MemoryBytes       uint64 `json:"memory_bytes"`
	StartFuel         uint64 `json:"start_fuel"`
	StartTimeoutMS    int64  `json:"start_timeout_ms"`
	FuelPerDecision   uint64 `json:"fuel_per_decision"`
	DecisionFuel      uint64 `json:"decision_fuel"`
	DecisionTimeoutMS int64  `json:"decision_timeout_ms"`
}

// NewPlan draws a session: x tables for the challenger, each drawn by
// DrawTable.
func NewPlan(id string, seed uint64, x int, challenger Entrant, pool []Entrant) (Plan, error) {
	if x < 1 {
		return Plan{}, fmt.Errorf("session: %d tables", x)
	}
	if len(pool) == 0 {
		return Plan{}, fmt.Errorf("session: the pool is empty")
	}
	p := newPlan(id, seed, challenger, pool)
	p.Tables, p.HandCap, p.Seconds, p.Grace = x, (SessionHands+x-1)/x, TableSeconds, GraceSeconds
	for t := range x {
		p.Table = append(p.Table, p.Draw(t))
	}
	if err := p.Check(); err != nil {
		return Plan{}, err
	}
	return p, nil
}

// OpenPlan is a session whose tables are not fixed in advance: any table
// number is drawn by DrawTable when it is played (RunTables), and a table
// plays until the session stops it (Options.Stop, Options.Deadline), with
// no hand cap and no minute of its own. Its plan has no tables, and
// Tables, HandCap, Seconds and Grace are 0. league: how many of the pool,
// from its start, are coaches' versions (Plan.League; 0 for none).
func OpenPlan(id string, seed uint64, challenger Entrant, pool []Entrant, league int) (Plan, error) {
	p := newPlan(id, seed, challenger, pool)
	p.League = league
	if err := p.Check(); err != nil {
		return Plan{}, err
	}
	return p, nil
}

func newPlan(id string, seed uint64, challenger Entrant, pool []Entrant) Plan {
	l := Limits().Filled()
	return Plan{Session: id, Seed: seed, Runner: RunnerVersion(), Setup: SetupSeconds,
		Limits: PlanLimits{MemoryBytes: l.MemoryBytes, StartFuel: l.StartFuel, StartTimeoutMS: l.StartTimeout.Milliseconds(),
			FuelPerDecision: l.FuelPerDecision, DecisionFuel: l.DecisionFuel, DecisionTimeoutMS: l.DecisionTimeout.Milliseconds()},
		Challenger: challenger, Pool: pool}
}

// DrawTable is table t (from 0) of a session with this seed and a pool of
// pool entrants: its own seed (TableSeed), and Seats-1 defenders drawn
// from the pool by that seed, the challenger in a chair drawn the same
// way. A table's defenders are all different when the pool has a bot for
// every defender's chair; a smaller pool is drawn from per chair, with
// repeats. It depends on nothing but its arguments, so a table drawn late
// is the same as one drawn with the plan.
func DrawTable(seed uint64, t, pool int) TablePlan {
	ts := TableSeed(seed, t)
	seats, at, draw := make([]int, Seats), stream(ts, "seats", 0).IntN(Seats), stream(ts, "defenders", 0)
	left := make([]int, pool) // the pool's bots not yet seated at this table
	for i := range left {
		left[i] = i
	}
	for c := range seats {
		seats[c] = -1
		if c == at {
			continue
		}
		if pool < Seats-1 {
			seats[c] = draw.IntN(pool)
			continue
		}
		k := draw.IntN(len(left))
		seats[c] = left[k]
		left = append(left[:k], left[k+1:]...)
	}
	return TablePlan{Table: t, Seed: ts, Seats: seats}
}

// Draw is table t of the plan: DrawTable with a pool of house bots
// (League 0); with a league, DrawLeague over the league's coaches.
func (p Plan) Draw(t int) TablePlan {
	if p.League == 0 {
		return DrawTable(p.Seed, t, len(p.Pool))
	}
	coaches := make([]string, p.League)
	for i, e := range p.Pool[:p.League] {
		coaches[i] = e.Account
	}
	return DrawLeague(p.Seed, t, coaches, len(p.Pool)-p.League)
}

// DrawLeague is table t (from 0) of a session whose pool is coaches'
// versions (coaches[i]: the account version i is of) and then `fill`
// house bots: its own seed (TableSeed), the challenger in a chair drawn
// as DrawTable draws it, and Seats-1 defenders, all different.
//
// The rule: no two bots of one coach sit at a session's table. So a
// table seats at most one version of each coach (the challenger's coach
// has none in the pool: the league server leaves its versions out, and
// sessionplan refuses them). The versions are taken in an order drawn by
// the table's seed, each skipped if its coach already sits, until every
// chair has one or the versions are gone; the chairs left are drawn from
// the fill. Every version is as likely as any other to come first, so a
// coach with more versions in the pool sits more often, with one of them.
// With Seats-1 coaches or fewer, every coach sits at every table. The
// defenders' chairs are drawn too. Pool indices: the league's
// 0..len(coaches)-1, the fill's after them.
func DrawLeague(seed uint64, t int, coaches []string, fill int) TablePlan {
	ts := TableSeed(seed, t)
	at := stream(ts, "seats", 0).IntN(Seats)
	order := func(from, n int, label string) []int {
		left := make([]int, n)
		for i := range left {
			left[i] = from + i
		}
		r, out := stream(ts, label, 0), []int{}
		for range n {
			k := r.IntN(len(left))
			out = append(out, left[k])
			left = append(left[:k], left[k+1:]...)
		}
		return out
	}
	defenders, sitting := []int{}, map[string]bool{}
	for _, v := range order(0, len(coaches), "league") {
		if len(defenders) == Seats-1 {
			break
		}
		if !sitting[coaches[v]] {
			sitting[coaches[v]] = true
			defenders = append(defenders, v)
		}
	}
	defenders = append(defenders, order(len(coaches), fill, "fill")...)[:Seats-1]
	r := stream(ts, "chairs", 0)
	r.Shuffle(len(defenders), func(i, j int) { defenders[i], defenders[j] = defenders[j], defenders[i] })
	seats := make([]int, Seats)
	for c := range seats {
		if c == at {
			seats[c] = -1
			continue
		}
		seats[c], defenders = defenders[0], defenders[1:]
	}
	return TablePlan{Table: t, Seed: ts, Seats: seats}
}

// Check is whether a plan can be played as it says, however it was made:
// its tables are the X it names, numbered from 0 in order (an open plan,
// X = 0, has none: OpenPlan), each a table checkTable passes; it has a
// pool; every entrant has a name of its own and a module; and no
// entrant's memory is above the plan's seat limit, which is this
// runner's (SeatMemory), the limit a seat is started within when its
// entrant names none.
func (p Plan) Check() error {
	if len(p.Table) != p.Tables || p.Tables < 0 {
		return fmt.Errorf("session: the plan has %d tables of %d", len(p.Table), p.Tables)
	}
	if len(p.Pool) == 0 {
		return fmt.Errorf("session: the pool is empty")
	}
	if p.League < 0 || p.League > len(p.Pool) || p.League > 0 && p.Tables > 0 {
		return fmt.Errorf("session: a league of %d in a pool of %d (a league only in an open plan)", p.League, len(p.Pool))
	}
	coaches := map[string]bool{}
	for i, e := range p.Pool {
		if (i < p.League) != (e.Account != "") {
			return fmt.Errorf("session: the pool's first %d are coaches' versions, each with its account, and no others: %q", p.League, e.Name)
		}
		if e.Account != "" {
			if e.Account == p.Owner {
				return fmt.Errorf("session: %q is the owner's: no two bots of one coach sit at a table", e.Name)
			}
			coaches[e.Account] = true
		}
	}
	if p.League > 0 && len(p.Pool)-p.League < Seats-1-min(len(coaches), Seats-1) {
		return fmt.Errorf("session: %d coaches and %d house bots leave chairs no one fills", len(coaches), len(p.Pool)-p.League)
	}
	if m := SeatMemory(); p.Limits.MemoryBytes != m {
		return fmt.Errorf("session: the plan's seat memory limit is %d bytes, this runner's %d", p.Limits.MemoryBytes, m)
	}
	names := map[string]bool{}
	for _, e := range append([]Entrant{p.Challenger}, p.Pool...) {
		if e.Name == "" || e.Module == "" {
			return fmt.Errorf("session: an entrant needs a name and a module sha: %+v", e)
		}
		if names[e.Name] {
			return fmt.Errorf("session: two entrants named %q", e.Name)
		}
		names[e.Name] = true
		if e.DataBytes >= p.Limits.MemoryBytes || e.Memory > p.Limits.MemoryBytes-e.DataBytes {
			return fmt.Errorf("session: %s's memory and data, %d and %d bytes, are above the plan's seat limit, %d",
				e.Name, e.Memory, e.DataBytes, p.Limits.MemoryBytes)
		}
	}
	for i, tp := range p.Table {
		if tp.Table != i {
			return fmt.Errorf("session: the plan's table %d is numbered %d", i, tp.Table)
		}
		if err := p.checkTable(tp); err != nil {
			return err
		}
	}
	return nil
}

// checkTable is whether tp has Seats chairs, one of them the challenger's
// and the rest the pool's.
func (p Plan) checkTable(tp TablePlan) error {
	if len(tp.Seats) != Seats {
		return fmt.Errorf("session: table %d has %d chairs, not %d", tp.Table, len(tp.Seats), Seats)
	}
	challengers := 0
	for c, e := range tp.Seats {
		switch {
		case e == -1:
			challengers++
		case e < 0 || e >= len(p.Pool):
			return fmt.Errorf("session: table %d's chair %d seats entrant %d of a pool of %d", tp.Table, c, e, len(p.Pool))
		}
	}
	if challengers != 1 {
		return fmt.Errorf("session: table %d seats the challenger %d times", tp.Table, challengers)
	}
	return nil
}

// JSON is the plan as written to plan.json; its SHA-256 is the plan_sha
// every record carries.
func (p Plan) JSON() []byte {
	b, err := json.MarshalIndent(p, "", "  ")
	if err != nil {
		panic(err) // a Plan always encodes
	}
	return append(b, '\n')
}

// SHA is the SHA-256 of the plan's JSON, hex.
func (p Plan) SHA() string { return hexSHA(p.JSON()) }

// Challenger is table t's challenger chair.
func (tp TablePlan) Challenger() int {
	for c, e := range tp.Seats {
		if e < 0 {
			return c
		}
	}
	panic("session: a table plan with no challenger")
}

// ModuleSHA is the SHA-256 of a wasm module, hex: an entrant's module_sha.
func ModuleSHA(wasm []byte) string { return hexSHA(wasm) }

// DataSHA is a bot's data's sha, hex: the SHA-256 of its manifest, a line
// "<path>\x00<size>\x00<sha256 of the file, hex>\n" for every file, in path
// order. The same files give the same sha wherever they are, and it can
// be made from the files' sizes and shas alone (as the server does from a
// submission's declared files) without their bytes. Data holding anything
// but files and folders (a link, a device) is an error, not skipped: a
// bot must not read what its sha leaves out.
func DataSHA(data fs.FS) (string, error) {
	var files []DataFile
	err := fs.WalkDir(data, ".", func(path string, d fs.DirEntry, err error) error {
		switch {
		case err != nil || d.IsDir():
		case d.Type().IsRegular():
			files = append(files, DataFile{Path: path})
		default:
			err = fmt.Errorf("session: %s in the data is neither a file nor a folder", path)
		}
		return err
	})
	if err != nil {
		return "", err
	}
	for i := range files {
		f, err := data.Open(files[i].Path)
		if err != nil {
			return "", err
		}
		h := sha256.New()
		files[i].Size, err = io.Copy(h, f)
		f.Close()
		if err != nil {
			return "", err
		}
		files[i].SHA = hex.EncodeToString(h.Sum(nil))
	}
	return ManifestSHA(files), nil
}

// DataFile is a file of a bot's data: its path in the data folder, its
// size, and its SHA-256, hex.
type DataFile struct {
	Path string
	Size int64
	SHA  string
}

// ManifestSHA is DataSHA from the files' paths, sizes and shas.
func ManifestSHA(files []DataFile) string {
	files = slices.Clone(files)
	slices.SortFunc(files, func(a, b DataFile) int { return strings.Compare(a.Path, b.Path) })
	h := sha256.New()
	for _, f := range files {
		fmt.Fprintf(h, "%s\x00%d\x00%s\n", f.Path, f.Size, f.SHA)
	}
	return hex.EncodeToString(h.Sum(nil))
}

func hexSHA(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

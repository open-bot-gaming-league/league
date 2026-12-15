package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

const (
	shaA = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	shaB = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	shaC = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
)

func ask(t *testing.T, req string) ([]byte, error) {
	t.Helper()
	var out bytes.Buffer
	err := run(strings.NewReader(req), &out)
	return out.Bytes(), err
}

func TestPlanIsTheJobsPlan(t *testing.T) {
	req := `{"session": "s-1", "owner": "github:1", "tables": 3, "memory_bytes": 68719476736, "hands": 40, "seed": "77",
		"challenger": {"name": "Mine & Ünïcode", "module_sha": "` + shaA + `", "data_sha": "` + shaB + `"},
		"pool": [{"name": "Badger", "module_sha": "` + shaB + `"}, {"name": "Orca", "module_sha": "` + shaA + `", "data_sha": "` + shaB + `"}]}`
	got, err := ask(t, req)
	if err != nil {
		t.Fatal(err)
	}
	// The job decodes the plan strictly and signs with p.JSON()'s sha:
	// the bytes written must be exactly that.
	var p session.Plan
	d := json.NewDecoder(bytes.NewReader(got))
	d.DisallowUnknownFields()
	if err := d.Decode(&p); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(p.JSON(), got) {
		t.Fatalf("the plan written is not its own JSON:\n%s", got)
	}
	cap := session.SeatMemory()
	want, err := session.NewPlan("s-1", 77, 3, session.Entrant{Name: "Mine & Ünïcode", Module: shaA, Data: shaB, Memory: cap},
		[]session.Entrant{{Name: "Badger", Module: shaB, Memory: cap}, {Name: "Orca", Module: shaA, Data: shaB, Memory: cap}})
	if err != nil {
		t.Fatal(err)
	}
	want.Owner, want.HandCap = "github:1", 40
	if !bytes.Equal(want.JSON(), got) {
		t.Fatalf("got\n%s\nwant\n%s", got, want.JSON())
	}
}

func TestNoSeedDrawsOne(t *testing.T) {
	req := `{"session": "s-1", "tables": 1, "memory_bytes": 17179869184, "challenger": {"name": "M", "module_sha": "` + shaA + `"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`
	a, err := ask(t, req)
	if err != nil {
		t.Fatal(err)
	}
	b, _ := ask(t, req)
	var p session.Plan
	json.Unmarshal(a, &p)
	if p.Seed == 0 || bytes.Equal(a, b) || p.HandCap != session.SessionHands {
		t.Fatalf("seed %d, cap %d, same plan twice: %v", p.Seed, p.HandCap, bytes.Equal(a, b))
	}
}

func TestRefused(t *testing.T) {
	ok := `"memory_bytes": 17179869184, "challenger": {"name": "M", "module_sha": "` + shaA + `"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]`
	for name, req := range map[string]string{
		"session id":    `{"session": "../x", "tables": 1, ` + ok + `}`,
		"empty id":      `{"session": "", "tables": 1, ` + ok + `}`,
		"tables":        `{"session": "s", "tables": 0, ` + ok + `}`,
		"hands":         `{"session": "s", "tables": 1, "hands": -1, ` + ok + `}`,
		"module sha":    `{"session": "s", "tables": 1, "memory_bytes": 17179869184, "challenger": {"name": "M", "module_sha": "AB"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`,
		"data sha":      `{"session": "s", "tables": 1, "memory_bytes": 17179869184, "challenger": {"name": "M", "module_sha": "` + shaA + `", "data_sha": "x"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`,
		"two names":     `{"session": "s", "tables": 1, "memory_bytes": 17179869184, "challenger": {"name": "B", "module_sha": "` + shaA + `"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`,
		"no pool":       `{"session": "s", "tables": 1, "memory_bytes": 17179869184, "challenger": {"name": "M", "module_sha": "` + shaA + `"}, "pool": []}`,
		"no memory":     `{"session": "s", "tables": 1, "challenger": {"name": "M", "module_sha": "` + shaA + `"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`,
		"too little":    `{"session": "s", "tables": 1, "memory_bytes": 3221225472, ` + ok[len(`"memory_bytes": 17179869184, `):] + `}`,
		"unknown field": `{"session": "s", "tables": 1, "extra": 1, ` + ok + `}`,
		"seed number":   `{"session": "s", "tables": 1, "seed": 5, ` + ok + `}`,
		"after":         `{"session": "s", "tables": 1, ` + ok + `} {}`,
	} {
		if out, err := ask(t, req); err == nil || len(out) != 0 {
			t.Errorf("%s: not refused (%v, %d bytes written)", name, err, len(out))
		}
	}
}

func TestSHAReadsAPlanAsTheJobDoes(t *testing.T) {
	got, err := ask(t, `{"session": "s-1", "tables": 2, "memory_bytes": 68719476736, "seed": "9", "challenger": {"name": "M & Ü", "module_sha": "`+shaA+`"}, "pool": [{"name": "B", "module_sha": "`+shaB+`"}]}`)
	if err != nil {
		t.Fatal(err)
	}
	var p session.Plan
	json.Unmarshal(got, &p)
	// The same plan, encoded otherwise (compact, keys in another order,
	// non-ASCII escaped): the same sha.
	var m map[string]any
	json.Unmarshal(got, &m)
	other, _ := json.Marshal(m)
	other = bytes.ReplaceAll(other, []byte("Ü"), []byte(`\u00dc`))
	for _, in := range [][]byte{got, other} {
		var out bytes.Buffer
		if err := planSHA(bytes.NewReader(in), &out); err != nil || strings.TrimSpace(out.String()) != p.SHA() {
			t.Fatalf("sha %q, %v; want %s", out.String(), err, p.SHA())
		}
	}
	m["extra"] = 1
	extra, _ := json.Marshal(m)
	if err := planSHA(bytes.NewReader(extra), new(bytes.Buffer)); err == nil {
		t.Fatal("a plan with a field the job does not know was read")
	}
}

// The tables are as many as the job's memory holds: the challenger at the
// seat limit and each other chair at the pool's largest reservation, the
// data counted once a sha; each entrant carries its reservation, at most
// what the seat leaves it beside its data, and its data's size.
func TestTablesFitTheMemory(t *testing.T) {
	const gib, mib = 1 << 30, 1 << 20
	seat := session.SeatMemory()
	pool := `[{"name": "B", "module_sha": "` + shaB + `", "data_sha": "` + shaA + `", "data_bytes": 209715200, "peak_bytes": 41943040},
		{"name": "O", "module_sha": "` + shaA + `", "data_sha": "` + shaA + `", "data_bytes": 209715200, "peak_bytes": 104857600}]`
	ask8 := func(want int, pool string) (session.Plan, error) {
		got, err := ask(t, `{"session": "s", "tables": `+strconv.Itoa(want)+`, "memory_bytes": 8589934592, "seed": "3",
			"challenger": {"name": "M", "module_sha": "`+shaA+`"}, "pool": `+pool+`}`)
		var p session.Plan
		json.Unmarshal(got, &p)
		return p, err
	}
	p, err := ask8(8, pool)
	if err != nil {
		t.Fatal(err)
	}
	// O's 100 MiB peak reserves 150 MiB: a table is the seat (1 GiB) + 5 x
	// 150 MiB; 8 GiB less 1 GiB of the job's own and 200 MiB of data (one sha).
	table := seat + 5*150*mib
	if want := int((8*gib - session.Overhead - 200*mib) / table); p.Tables != want || want != 3 {
		t.Fatalf("%d tables, want %d", p.Tables, want)
	}
	if p.Challenger.Memory != seat || p.Pool[0].Memory != 64*mib || p.Pool[1].Memory != 150*mib ||
		p.Challenger.DataBytes != 0 || p.Pool[0].DataBytes != 200*mib || p.Pool[1].DataBytes != 200*mib {
		t.Fatalf("reserved %d, %d, %d", p.Challenger.Memory, p.Pool[0].Memory, p.Pool[1].Memory)
	}
	if p, _ := ask8(2, pool); p.Tables != 2 {
		t.Fatalf("%d tables, want the 2 asked for", p.Tables)
	}
	// A defender never measured is reserved all the seat leaves beside its data.
	unmeasured := `[{"name": "B", "module_sha": "` + shaB + `", "peak_bytes": 41943040}, {"name": "N", "module_sha": "` + shaA + `", "data_sha": "` + shaC + `", "data_bytes": 314572800}]`
	if p, err := ask8(8, unmeasured); err != nil || p.Pool[1].Memory != seat-300*mib || p.Tables != int((8*gib-session.Overhead-300*mib)/(seat+5*(seat-300*mib))) {
		t.Fatalf("%d tables, N reserved %d, %v", p.Tables, p.Pool[1].Memory, err)
	}
	// A challenger never measured has all the seat leaves beside its data.
	got, err := ask(t, `{"session": "s", "tables": 1, "memory_bytes": 8589934592, "seed": "3",
		"challenger": {"name": "M", "module_sha": "`+shaA+`", "data_sha": "`+shaC+`", "data_bytes": 314572800}, "pool": `+pool+`}`)
	var withData session.Plan
	if err != nil || json.Unmarshal(got, &withData) != nil || withData.Challenger.Memory != seat-300*mib || withData.Challenger.DataBytes != 300*mib {
		t.Fatalf("a challenger with 300 MiB of data: %+v, %v", withData.Challenger, err)
	}
	// Data that fills the seat leaves it no memory: refused.
	full := `[{"name": "F", "module_sha": "` + shaB + `", "data_sha": "` + shaC + `", "data_bytes": ` + strconv.FormatUint(seat, 10) + `}]`
	if _, err := ask8(1, full); err == nil || !strings.Contains(err.Error(), "F's memory and data") {
		t.Fatalf("data the size of a seat: %v", err)
	}
}

// A challenger measured at its check is reserved from its peak, so a job
// holds more of its tables; one never measured keeps the whole seat
// limit (an 8 GiB job: 5 tables).
func TestMeasuredChallengerPacksMoreTables(t *testing.T) {
	plan := func(peak uint64) session.Plan {
		t.Helper()
		req := fmt.Sprintf(`{"session": "s-1", "tables": 8, "memory_bytes": %d, "seed": "5", `+
			`"challenger": {"name": "M", "module_sha": "%s", "peak_bytes": %d}, `+
			`"pool": [{"name": "Orca", "module_sha": "%s", "peak_bytes": 51904512}, {"name": "Badger", "module_sha": "%s", "peak_bytes": 10551296}]}`,
			8<<30, shaA, peak, shaB, shaC)
		got, err := ask(t, req)
		if err != nil {
			t.Fatal(err)
		}
		var p session.Plan
		if err := json.Unmarshal(got, &p); err != nil {
			t.Fatal(err)
		}
		return p
	}
	if p := plan(0); p.Tables != 5 || p.Challenger.Memory != session.SeatMemory() {
		t.Errorf("never measured: %d tables, challenger reserved %d MiB", p.Tables, p.Challenger.Memory>>20)
	}
	if p := plan(44 << 20); p.Tables != session.MaxTables || p.Challenger.Memory != session.ChallengerFloor {
		t.Errorf("measured at 44 MiB: %d tables, challenger reserved %d MiB", p.Tables, p.Challenger.Memory>>20)
	}
}

// An open request draws an open plan, with each seat's reservation as a
// fixed plan's; tables, memory or hands with it are refused.
func TestOpenPlan(t *testing.T) {
	body := `"session": "s-2", "owner": "github:1", "seed": "9",
		"challenger": {"name": "Mine", "module_sha": "` + shaA + `", "peak_bytes": 41943040},
		"pool": [{"name": "Badger", "module_sha": "` + shaB + `", "peak_bytes": 20971520}]`
	got, err := ask(t, `{"open": true, `+body+`}`)
	if err != nil {
		t.Fatal(err)
	}
	var p session.Plan
	if err := json.Unmarshal(got, &p); err != nil {
		t.Fatal(err)
	}
	want, err := session.OpenPlan("s-2", 9, session.Entrant{Name: "Mine", Module: shaA, Memory: session.ChallengerReserve(41943040, 0)},
		[]session.Entrant{{Name: "Badger", Module: shaB, Memory: session.Reserve(20971520, 0)}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	want.Owner = "github:1"
	if !bytes.Equal(got, want.JSON()) || p.Tables != 0 {
		t.Fatalf("got\n%s\nwant\n%s", got, want.JSON())
	}
	for _, extra := range []string{`"tables": 2`, `"memory_bytes": 1`, `"hands": 5`} {
		if _, err := ask(t, `{"open": true, `+extra+`, `+body+`}`); err == nil {
			t.Errorf("open with %s: no error", extra)
		}
	}
}

// A pool with a league draws an open plan whose first `league` entrants
// carry their account and version; only an open plan has one, and the
// plan checks it (a league entrant has an account, a fill bot none).
func TestALeaguePool(t *testing.T) {
	fish := ""
	for _, f := range []string{"Bass", "Piranha", "Sturgeon", "Archerfish", "Stickleback"} {
		fish += `, {"name": "` + f + `", "module_sha": "` + shaC + `"}`
	}
	body := `"session": "s-3", "owner": "github:1", "seed": "9", "league": 2,
		"challenger": {"name": "Mine", "module_sha": "` + shaA + `"},
		"pool": [{"name": "theirs v3", "module_sha": "` + shaB + `", "account": "github:2", "version": 3},
		         {"name": "other v1", "module_sha": "` + shaB + `", "account": "github:5", "version": 1}` + fish + `]`
	got, err := ask(t, `{"open": true, `+body+`}`)
	if err != nil {
		t.Fatal(err)
	}
	var p session.Plan
	if err := json.Unmarshal(got, &p); err != nil {
		t.Fatal(err)
	}
	if p.League != 2 || p.Pool[0].Account != "github:2" || p.Pool[0].Version != 3 || p.Pool[2].Account != "" || len(p.Pool) != 7 {
		t.Fatalf("%+v", p)
	}
	if _, err := ask(t, `{"tables": 1, "memory_bytes": 68719476736, `+body+`}`); err == nil {
		t.Error("a fixed plan with a league: no error")
	}
	house := `"session": "s-4", "owner": "github:1", "seed": "9", "league": 1,
		"challenger": {"name": "Mine", "module_sha": "` + shaA + `"}, "pool": [{"name": "Badger", "module_sha": "` + shaB + `"}]`
	if _, err := ask(t, `{"tables": 1, "memory_bytes": 68719476736, `+house+`}`); err == nil {
		t.Error("a fixed plan asked for a league, with none to seat: drawn as if it had not asked")
	}
	if _, err := ask(t, `{"open": true, `+strings.Replace(body, `"league": 2`, `"league": 3`, 1)+`}`); err == nil {
		t.Error("a league naming a house bot: no error")
	}
	if _, err := ask(t, `{"open": true, `+strings.Replace(body, `"account": "github:5"`, `"account": "github:1"`, 1)+`}`); err == nil {
		t.Error("the owner's own version defending: no error")
	}
}

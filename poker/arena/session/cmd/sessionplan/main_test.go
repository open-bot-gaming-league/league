package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

const (
	shaA = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	shaB = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
)

func ask(t *testing.T, req string) ([]byte, error) {
	t.Helper()
	var out bytes.Buffer
	err := run(strings.NewReader(req), &out)
	return out.Bytes(), err
}

func TestPlanIsTheJobsPlan(t *testing.T) {
	req := `{"session": "s-1", "owner": "github:1", "tables": 3, "hands": 40, "seed": "77",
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
	want, err := session.NewPlan("s-1", 77, 3, session.Entrant{Name: "Mine & Ünïcode", Module: shaA, Data: shaB},
		[]session.Entrant{{Name: "Badger", Module: shaB}, {Name: "Orca", Module: shaA, Data: shaB}})
	if err != nil {
		t.Fatal(err)
	}
	want.Owner, want.HandCap = "github:1", 40
	if !bytes.Equal(want.JSON(), got) {
		t.Fatalf("got\n%s\nwant\n%s", got, want.JSON())
	}
}

func TestNoSeedDrawsOne(t *testing.T) {
	req := `{"session": "s-1", "tables": 1, "challenger": {"name": "M", "module_sha": "` + shaA + `"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`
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
	ok := `"challenger": {"name": "M", "module_sha": "` + shaA + `"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]`
	for name, req := range map[string]string{
		"session id":    `{"session": "../x", "tables": 1, ` + ok + `}`,
		"empty id":      `{"session": "", "tables": 1, ` + ok + `}`,
		"tables":        `{"session": "s", "tables": 0, ` + ok + `}`,
		"hands":         `{"session": "s", "tables": 1, "hands": -1, ` + ok + `}`,
		"module sha":    `{"session": "s", "tables": 1, "challenger": {"name": "M", "module_sha": "AB"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`,
		"data sha":      `{"session": "s", "tables": 1, "challenger": {"name": "M", "module_sha": "` + shaA + `", "data_sha": "x"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`,
		"two names":     `{"session": "s", "tables": 1, "challenger": {"name": "B", "module_sha": "` + shaA + `"}, "pool": [{"name": "B", "module_sha": "` + shaB + `"}]}`,
		"no pool":       `{"session": "s", "tables": 1, "challenger": {"name": "M", "module_sha": "` + shaA + `"}, "pool": []}`,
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
	got, err := ask(t, `{"session": "s-1", "tables": 2, "seed": "9", "challenger": {"name": "M & Ü", "module_sha": "`+shaA+`"}, "pool": [{"name": "B", "module_sha": "`+shaB+`"}]}`)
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

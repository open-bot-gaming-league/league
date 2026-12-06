package session

import (
	"context"
	"encoding/json"
	"math"
	"math/rand/v2"
	"strings"
	"testing"
	"time"
)

// The merge is exact and order-free: the records in any order give the same
// result, and its sums are a direct recount of the challenger's hands in
// the hand logs.
func TestMergeIsExactAndOrderFree(t *testing.T) {
	p, c, s := plan(t, 5), newClock(), newCalls(t)
	p.HandCap = 200
	recs, err := Run(context.Background(), p, Options{Seat: seatTicking(c, time.Millisecond), Sink: s, Clock: c})
	if err != nil {
		t.Fatal(err)
	}
	m, err := Merge(p, recs)
	if err != nil {
		t.Fatal(err)
	}
	want, _ := json.Marshal(m)
	r := rand.New(rand.NewPCG(1, 1))
	for range 20 {
		sh := append([]TableRecord(nil), recs...)
		r.Shuffle(len(sh), func(i, j int) { sh[i], sh[j] = sh[j], sh[i] })
		got, _ := Merge(p, sh)
		if b, _ := json.Marshal(got); string(b) != string(want) {
			t.Fatalf("order changed the merge:\n%s\n%s", b, want)
		}
	}
	var n, net int64
	var sq, sum, sum2 float64
	for i, tp := range p.Table {
		ch := tp.Challenger()
		for _, l := range s.lines[i] {
			x := int64(l.Seats[ch].Stack - l.Seats[ch].Start)
			n, net, sq = n+1, net+x, sq+float64(x*x)
			sum, sum2 = sum+float64(x), sum2+float64(x*x)
		}
	}
	if int64(m.Hands) != n || m.Net != net || m.Hands != 5*200 || m.Tables != 5 || m.Stops["cap"] != 5 {
		t.Fatalf("merged %d hands, %d net; recount %d, %d", m.Hands, m.Net, n, net)
	}
	if got, _ := json.Number(m.SumSq).Float64(); got != sq {
		t.Fatalf("sumsq %s, recount %.0f", m.SumSq, sq)
	}
	mean := sum / float64(n)
	se := math.Sqrt((sum2 - float64(n)*mean*mean) / float64(n-1) / float64(n))
	if math.Abs(m.BB100-mean) > 1e-9 || math.Abs(m.SE-se) > 1e-6*se || m.NetBB != float64(net)/100 {
		t.Fatalf("bb/100 %.6f ± %.6f, recount %.6f ± %.6f", m.BB100, m.SE, mean, se)
	}
}

// Sums past what an int64 squares to merge exactly; records from two
// sessions or plans, one table twice, a table the plan does not have, or a
// plan's table with no record are refused.
func TestMergeRefusesAndStaysExact(t *testing.T) {
	p := plan(t, 2)
	sha := p.SHA()
	big := TableRecord{Session: p.Session, PlanSHA: sha, Table: 0, Chal: Sums{Hands: 1, Net: 3e9, SumSq: "9000000000000000000"}}
	other := big
	other.Table = 1
	m, err := Merge(p, []TableRecord{big, other})
	if err != nil || m.SumSq != "18000000000000000000" || m.Net != 6e9 || m.Tables != 2 {
		t.Fatalf("%v %+v", err, m)
	}
	third := big
	third.Table = 2
	for name, rs := range map[string][]TableRecord{
		"twice":          {big, big},
		"other session":  {big, {Session: "t", PlanSHA: sha, Table: 1}},
		"other plan":     {big, {Session: p.Session, PlanSHA: "q", Table: 1}},
		"none":           {},
		"one missing":    {other},
		"past the plan":  {big, third},
		"below the plan": {other, {Session: p.Session, PlanSHA: sha, Table: -1}},
		"bad sumsq":      {big, {Session: p.Session, PlanSHA: sha, Table: 1, Chal: Sums{Hands: 2, SumSq: "x"}}},
	} {
		if _, err := Merge(p, rs); err == nil {
			t.Errorf("%s: merged", name)
		}
	}
	if _, err := Merge(p, []TableRecord{other}); err == nil || !strings.Contains(err.Error(), "no record of table [0], of 2") {
		t.Errorf("a missing table: %v", err)
	}
}

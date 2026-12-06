package session

import (
	"fmt"
	"math"
	"math/big"
	"sort"
)

// SessionResult is a session's tables merged: the challenger's hands over
// all of them, pooled, unweighted. Its sums are exact and the merge does
// not depend on the records' order. Amounts are chips, 100 to a big blind.
type SessionResult struct {
	V       int    `json:"v"`
	Session string `json:"session"`
	PlanSHA string `json:"plan_sha"`
	Runner  string `json:"runner"`
	Tables  int    `json:"tables"`
	Hands   int    `json:"hands"`
	Net     int64  `json:"net"` // chips: its net over every table, rebuys counted as chips put in
	SumSq   string `json:"sumsq"`
	Bought  int64  `json:"bought"`
	Rebuys  int    `json:"rebuys"`
	// BB100 is big blinds won a hundred hands, the mean of its per-hand
	// results; SE its standard error, over all hands pooled. NetBB is the
	// net in big blinds over all the tables, rebuys counted as chips lost.
	BB100 float64 `json:"bb_per_100"`
	SE    float64 `json:"se_bb_per_100"`
	NetBB float64 `json:"net_bb"`
	// Hz is the tables' hands a second added up, as their records last
	// gave them; Stops counts the tables by why they stopped.
	Hz    float64        `json:"hz"`
	Stops map[string]int `json:"stops"`
	Table []TableSummary `json:"table"` // by table number
}

// TableSummary is one table in a SessionResult.
type TableSummary struct {
	Table int     `json:"table"`
	Hands int     `json:"hands"`
	Net   int64   `json:"net"`
	Hz    float64 `json:"hz"`
	Stop  string  `json:"stop_reason"`
}

// Merge merges the table records of plan p's session, the last of each
// table: one for every table the plan has, of its session and plan, or an
// error. A table missing (its record lost, or not yet arrived) is never
// merged as a smaller session.
func Merge(p Plan, rs []TableRecord) (SessionResult, error) {
	sha := p.SHA()
	m := SessionResult{V: Version, Session: p.Session, PlanSHA: sha, Tables: p.Tables, Stops: map[string]int{}}
	if len(rs) > 0 {
		m.Runner = rs[0].Runner
	}
	var sq big.Int
	seen := map[int]bool{}
	for _, r := range rs {
		if r.Session != m.Session || r.PlanSHA != m.PlanSHA {
			return SessionResult{}, fmt.Errorf("session: table %d is of session %s (plan %s), not %s (plan %s)",
				r.Table, r.Session, r.PlanSHA, m.Session, m.PlanSHA)
		}
		if r.Table < 0 || r.Table >= p.Tables {
			return SessionResult{}, fmt.Errorf("session: table %d, of a plan of %d tables", r.Table, p.Tables)
		}
		if seen[r.Table] {
			return SessionResult{}, fmt.Errorf("session: table %d twice", r.Table)
		}
		seen[r.Table] = true
		var x big.Int
		if _, ok := x.SetString(r.Chal.SumSq, 10); !ok && r.Chal.Hands > 0 {
			return SessionResult{}, fmt.Errorf("session: table %d: sumsq %q", r.Table, r.Chal.SumSq)
		}
		sq.Add(&sq, &x)
		m.Hands += r.Chal.Hands
		m.Net += r.Chal.Net
		m.Bought += r.Chal.Bought
		m.Rebuys += r.Chal.Rebuys
		m.Stops[r.Stop]++
		m.Table = append(m.Table, TableSummary{Table: r.Table, Hands: r.Chal.Hands, Net: r.Chal.Net, Hz: r.Wall.Hz, Stop: r.Stop})
	}
	if len(seen) != p.Tables {
		var missing []int
		for t := range p.Tables {
			if !seen[t] {
				missing = append(missing, t)
			}
		}
		return SessionResult{}, fmt.Errorf("session: no record of table %v, of %d", missing, p.Tables)
	}
	sort.Slice(m.Table, func(i, j int) bool { return m.Table[i].Table < m.Table[j].Table })
	for _, t := range m.Table { // in table order, so the float sum is the same whatever order came in
		m.Hz += t.Hz
	}
	m.SumSq = sq.String()
	m.NetBB = float64(m.Net) / BigBlind
	if m.Hands > 0 {
		// A hand's result in chips is its result in big blinds a hundred hands.
		n := float64(m.Hands)
		m.BB100 = float64(m.Net) / n
		if m.Hands > 1 {
			// variance = (sumsq - net²/n) / (n-1), in exact arithmetic before the one rounding
			num := new(big.Rat).SetInt(&sq)
			nn := new(big.Rat).SetInt64(m.Net)
			nn.Mul(nn, nn).Quo(nn, new(big.Rat).SetInt64(int64(m.Hands)))
			num.Sub(num, nn).Quo(num, new(big.Rat).SetInt64(int64(m.Hands-1)))
			v, _ := num.Float64()
			m.SE = math.Sqrt(v / n)
		}
	}
	return m, nil
}

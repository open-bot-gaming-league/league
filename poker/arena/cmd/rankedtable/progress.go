package main

import (
	"encoding/json"
	"fmt"
	"io"
	"time"

	"github.com/open-bot-gaming-league/league/poker/engine/league"
)

// progress writes a table's progress as it plays, for the runner's log:
// one line a finished pair, and one when the table is done. Each line is
// one JSON object, which Cloud Logging keeps as a structured entry
// (message is the text it shows; the rest can be queried).
type progress struct {
	w     io.Writer
	seats map[int]*seatTotal // by seat: its finished pairs summed
}

func newProgress(w io.Writer) *progress { return &progress{w: w, seats: map[int]*seatTotal{}} }

// pairLine is a finished pair's line.
type pairLine struct {
	Severity string     `json:"severity"`
	Message  string     `json:"message"`
	Event    string     `json:"event"` // "pair"
	Done     int        `json:"done"`  // pairs finished so far, this one included
	Of       int        `json:"of"`
	WallS    float64    `json:"wall_s"` // the pair's, its bots' loads included
	Hands    int        `json:"hands"`
	CPUS     *float64   `json:"cpu_s"` // the process's CPU since the table started; null where not measured
	Sides    [2]sideUse `json:"sides"`
}

// sideUse is one seat's use: in one pair (pairLine), or summed over its
// pairs (doneLine). The metered fields are absent for a bot that is not
// sandboxed.
type sideUse struct {
	Seat      int      `json:"seat"`
	Name      string   `json:"name"`
	Pairs     int      `json:"pairs,omitempty"` // doneLine only
	Decisions int64    `json:"decisions"`
	ActS      float64  `json:"act_s"` // wall time in its decisions
	Fuel      *int64   `json:"fuel,omitempty"`
	ReadCalls *int64   `json:"read_calls,omitempty"` // reads of its data, its loads' included
	ReadBytes *int64   `json:"read_bytes,omitempty"`
	ReadS     *float64 `json:"read_s,omitempty"` // wall time the host spent in those reads
	LoadS     *float64 `json:"load_s,omitempty"` // wall time of its loads
}

// seatTotal is a seat's pairs so far, for the table's last line.
type seatTotal struct {
	name                       string
	pairs                      int
	decisions                  int64
	act, read, load            time.Duration
	fuel, readCalls, readBytes int64
	metered                    bool
}

// pair is league.Config.OnPair: it writes the pair's line and adds the
// pair to its seats' totals.
func (p *progress) pair(d league.PairDone) {
	l := pairLine{Severity: "INFO", Event: "pair", Done: d.Done, Of: d.Of, WallS: seconds(d.Wall), Hands: d.Result.Hands}
	if d.CPU >= 0 {
		cpu := seconds(d.CPU)
		l.CPUS = &cpu
	}
	for k, seat := range d.Seats {
		s := d.Side[k]
		t := p.seats[seat]
		if t == nil {
			t = &seatTotal{name: d.Names[k]}
			p.seats[seat] = t
		}
		t.pairs++
		t.decisions += s.Decisions
		t.act += s.Act
		u := sideUse{Seat: seat, Name: d.Names[k], Decisions: s.Decisions, ActS: seconds(s.Act)}
		if m := s.Usage; m != nil {
			t.metered = true
			t.fuel += m.Fuel
			t.readCalls += m.ReadCalls
			t.readBytes += m.BytesRead
			t.read += m.ReadTime
			t.load += m.LoadTime
			u.meter(m.Fuel, m.ReadCalls, m.BytesRead, m.ReadTime, m.LoadTime)
		}
		l.Sides[k] = u
	}
	l.Message = fmt.Sprintf("pair %d/%d done: seat %d %s vs seat %d %s, %d hands in %.1f s",
		d.Done, d.Of, d.Seats[0], d.Names[0], d.Seats[1], d.Names[1], d.Result.Hands, l.WallS)
	p.write(l)
}

func (u *sideUse) meter(fuel, readCalls, readBytes int64, read, load time.Duration) {
	readS, loadS := seconds(read), seconds(load)
	u.Fuel, u.ReadCalls, u.ReadBytes, u.ReadS, u.LoadS = &fuel, &readCalls, &readBytes, &readS, &loadS
}

// doneLine is the table's last line.
type doneLine struct {
	Severity string    `json:"severity"`
	Message  string    `json:"message"`
	Event    string    `json:"event"` // "table done"
	Pairs    int       `json:"pairs"`
	WallS    float64   `json:"wall_s"`
	CPUS     *float64  `json:"cpu_s"`
	Seats    []sideUse `json:"seats"` // in seat order
}

// done writes the table's line: its wall and CPU time (the record's), and
// each seat's use summed over its pairs.
func (p *progress) done(rec *league.Record) {
	l := doneLine{Severity: "INFO", Event: "table done", Pairs: len(rec.Pairs), WallS: rec.Measured.WallS, CPUS: rec.Measured.CPUS}
	for seat := range rec.Seats {
		t := p.seats[seat]
		if t == nil {
			t = &seatTotal{name: rec.Seats[seat].Name}
		}
		u := sideUse{Seat: seat, Name: t.name, Pairs: t.pairs, Decisions: t.decisions, ActS: seconds(t.act)}
		if t.metered {
			u.meter(t.fuel, t.readCalls, t.readBytes, t.read, t.load)
		}
		l.Seats = append(l.Seats, u)
	}
	cpu := "CPU not measured"
	if l.CPUS != nil {
		cpu = fmt.Sprintf("%.1f s CPU", *l.CPUS)
	}
	l.Message = fmt.Sprintf("table done: %d pairs in %.1f s wall, %s", l.Pairs, l.WallS, cpu)
	p.write(l)
}

// stageLine is staging's line, written before play.
type stageLine struct {
	Severity string   `json:"severity"`
	Message  string   `json:"message"`
	Event    string   `json:"event"` // "stage"
	Staged   bool     `json:"staged"`
	Why      string   `json:"why,omitempty"` // not staged: why
	Files    int      `json:"files,omitempty"`
	Bytes    int64    `json:"bytes,omitempty"`
	Seconds  *float64 `json:"seconds,omitempty"`
	MBPerS   *float64 `json:"mb_per_s,omitempty"` // 10^6 bytes a second
}

// stage writes staging's line.
func (p *progress) stage(r stageResult) {
	l := stageLine{Severity: "INFO", Event: "stage", Staged: r.Staged, Why: r.Why, Files: r.Files, Bytes: r.Bytes}
	if !r.Staged {
		l.Severity = "WARNING"
		l.Message = fmt.Sprintf("the challenger's data is not staged: %s; it plays from where it is", r.Why)
		p.write(l)
		return
	}
	secs := seconds(r.Elapsed)
	rate := float64(int64(float64(r.Bytes)/1e6/max(r.Elapsed.Seconds(), 1e-6)*10+0.5)) / 10
	l.Seconds, l.MBPerS = &secs, &rate
	files := "files"
	if r.Files == 1 {
		files = "file"
	}
	l.Message = fmt.Sprintf("staged the challenger's data: %d %s, %d bytes in %.1f s (%.1f MB/s)", r.Files, files, r.Bytes, secs, rate)
	p.write(l)
}

// write writes one line. A log that cannot be written does not stop the
// table: the record is what counts.
func (p *progress) write(line any) {
	b, err := json.Marshal(line)
	if err != nil {
		panic(err) // the lines are plain structs: cannot happen
	}
	p.w.Write(append(b, '\n'))
}

// seconds is d in seconds, to the millisecond.
func seconds(d time.Duration) float64 {
	return float64(d.Round(time.Millisecond)) / float64(time.Second)
}

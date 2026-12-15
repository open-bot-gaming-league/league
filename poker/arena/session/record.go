package session

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"math/big"
	"os"
	"path/filepath"
	"time"
)

// Version is the version of every record and hand-log line a session
// writes: a reader of old sessions knows which shape it holds.
const Version = 1

// TableRecord is one table's progress, whole: each one written replaces
// the last, so a reader needs only the newest, and one delivered twice or
// late (a lower seq) changes nothing. Its key is (session, table, seq).
// Amounts are chips, 100 to a big blind. Wall holds every number that
// depends on the machine; a rerun of a table to the same hand count gives
// the same record but for Wall and seq.
type TableRecord struct {
	V       int    `json:"v"`
	Session string `json:"session"`
	Table   int    `json:"table"`
	Seq     int    `json:"seq"` // from 1, one more at each write
	PlanSHA string `json:"plan_sha"`
	Runner  string `json:"runner"` // the source revision of the program that played it (RunnerVersion), which may not be the plan's
	Seed    uint64 `json:"table_seed,string"`
	HandCap int    `json:"hand_cap"` // 0: none (an open plan)
	// State is loading (the seats starting), hand1 (the untimed first
	// hand), running, done or failed (the table could not go on: Error).
	State string `json:"state"`
	// Stop, once done or failed, is why: one of StopReasons.
	Stop    string        `json:"stop_reason,omitempty"`
	Error   string        `json:"error,omitempty"`
	Hands   int           `json:"hands"`
	Chal    Sums          `json:"chal"`
	Entries []EntryRecord `json:"entries"` // every bot that sat, in the order it sat down
	Wall    Wall          `json:"wall"`
}

// Why a table stopped (TableRecord.Stop). The runner writes no other
// value; the league's pages give each one words (mcp/session_dir.py
// STOPS), and their test reads this block.
const (
	StopCap             = "cap"              // the plan's hand cap
	StopClock           = "clock"            // the table's minute of play
	StopSessionDeadline = "session_deadline" // the plan's deadline for the session
	StopDeadline        = "deadline"         // Options.Deadline: its wave's deadline
	StopStopped         = "stopped"          // Options.Stop: the session was stopped
	StopOutgrowth       = "outgrowth"        // a seat outgrew its memory (Options.EndOnOutgrowth); its entry has Outgrew
	StopFault           = "fault"            // the challenger stopped for good
	StopHost            = "host"             // the host stopped the table
	StopError           = "error"            // the table could not go on (Error)
)

// Sums are the challenger's hands as integers, so that tables merge
// exactly in any order: the count, the sum of its result in each hand
// (its net: chips now less chips bought) and the sum of their squares, a
// decimal string because it can pass what a JSON number holds.
type Sums struct {
	Hands   int    `json:"hands"`
	Net     int64  `json:"net"`
	SumSq   string `json:"sumsq"`
	Bought  int64  `json:"bought"`
	Rebuys  int    `json:"rebuys"`
	MaxUp   int64  `json:"max_up"`   // the highest its running net reached
	MaxDown int64  `json:"max_down"` // the lowest
}

// EntryRecord is one bot's time in a chair (Entry) and how its sandbox
// went (arena.Report).
type EntryRecord struct {
	Chair      int    `json:"chair"`
	Name       string `json:"name"`
	Module     string `json:"module_sha"`
	Data       string `json:"data_sha,omitempty"` // its Entrant's data sha: with module_sha, the bot that sat
	Challenger bool   `json:"challenger,omitempty"`
	From       int    `json:"from"`
	To         int    `json:"to"` // less than from if it never played a hand
	Stack      int    `json:"stack"`
	Bought     int    `json:"bought"`
	Rebuys     int    `json:"rebuys"`
	Off        int    `json:"off"` // chips moved off the table (Entry.Off); in net
	Net        int    `json:"net"`
	// Fault is why it stood up, if it did; FaultWall says the wall clock
	// stopped it, not fuel: the one stop that depends on the machine.
	Fault     string `json:"fault,omitempty"`
	FaultWall bool   `json:"fault_wallclock,omitempty"`
	// Outgrew says its fault was a memory fault: it needed more than its
	// seat's memory. Its Memory is then a lower bound of what it needs.
	Outgrew   bool   `json:"outgrew,omitempty"`
	Decisions int    `json:"decisions"`
	Played    int    `json:"played"`  // its own move played
	Illegal   int    `json:"illegal"` // an illegal move, checked or folded for it
	Errors    int    `json:"errors"`  // it replied with an error
	StartFuel uint64 `json:"start_fuel"`
	Fuel      uint64 `json:"fuel"`
	MaxFuel   uint64 `json:"max_decision_fuel"`
	Memory    uint64 `json:"memory_bytes"`
	// FirstError is its first error or illegal move; Output the start of
	// what it wrote. Output is in the last record only.
	FirstError string    `json:"first_error,omitempty"`
	Output     string    `json:"output,omitempty"`
	Wall       EntryWall `json:"wall"`
}

// Wall is a table's numbers that depend on the machine, in milliseconds.
type Wall struct {
	LoadMS    int64   `json:"load_ms"`              // the seats' loads
	ReplaceMS int64   `json:"replace_ms"`           // the replacements' loads, outside the minute
	Clock0    string  `json:"clock0,omitempty"`     // when hand 1 ended, RFC 3339: the minute of play from hand 2 starts
	ElapsedMS int64   `json:"elapsed_ms"`           // the minute so far: since clock0, less replace_ms after it
	Hz        float64 `json:"hz"`                   // hands a second since the latest record 5 s or more before
	UpdatedAt string  `json:"updated_at,omitempty"` // when this record was made, RFC 3339
	Times     Times   `json:"times"`
}

// Times is when each of a table's steps happened, RFC 3339; "" if it has
// not yet, or its runner was not told (a caller that leaves Options' times
// zero). Every record carries them all so far, so the newest has the
// table's whole timeline. When its hand 1 ended is Wall.Clock0.
type Times struct {
	Up      string `json:"up,omitempty"`      // its task started (Options.Up)
	Loading string `json:"loading,omitempty"` // its first record, loading, was made
	Ready   string `json:"ready,omitempty"`   // its bots were fetched and loaded (Options.Ready)
	Hand1   string `json:"hand1,omitempty"`   // its seats started: hand 1 is dealt
	Ended   string `json:"ended,omitempty"`   // its last record was made
}

// stamp is t in RFC 3339 with its fraction, "" for the zero time.
func stamp(t time.Time) string {
	if t.IsZero() {
		return ""
	}
	return t.UTC().Format(time.RFC3339Nano)
}

// EntryWall is a bot's numbers that depend on the machine, in milliseconds.
type EntryWall struct {
	StartMS    int64 `json:"start_ms"`
	DecisionMS int64 `json:"decision_ms"`
	ReadMS     int64 `json:"read_ms"`
}

// tally adds up the challenger's hands into Sums.
type tally struct {
	hands           int
	net, up, down   int64
	sq              big.Int
	bought0, rebuy0 int
}

func (t *tally) add(net int) {
	t.hands++
	t.net += int64(net)
	var n big.Int
	n.SetInt64(int64(net))
	t.sq.Add(&t.sq, n.Mul(&n, &n))
	t.up, t.down = max(t.up, t.net), min(t.down, t.net)
}

func (t *tally) sums(e Entry) Sums {
	return Sums{Hands: t.hands, Net: t.net, SumSq: t.sq.String(), Bought: int64(e.Bought), Rebuys: e.Rebuys,
		MaxUp: t.up, MaxDown: t.down}
}

// HandLine is one hand of a table, whole and finished, as the hand log
// stores it: the facts a replay or a player's statistics need, every
// seat's cards included, in the shapes the ring table's page reads. Its
// key is (session, table, hand). WallMS depends on the machine, as the
// records' Wall does: a rerun of a table gives the same lines but for it.
type HandLine struct {
	V        int        `json:"v"`
	Session  string     `json:"session"`
	Table    int        `json:"table"`
	Hand     int        `json:"hand"`
	Button   int        `json:"button"`
	Blinds   []Blind    `json:"blinds"`
	Board    []string   `json:"board"`
	Showdown bool       `json:"showdown"`
	Seats    []HandSeat `json:"seats"`
	Events   []Event    `json:"events"`
	Pots     []Pot      `json:"pots"`
	Returned *Blind     `json:"returned,omitempty"`
	// WallMS is when the hand ended, in milliseconds from when the table's
	// hand 1 was dealt (its records' Wall.Times.Hand1): with it a reader
	// puts the hands of all a session's tables in the order they were played.
	WallMS int64 `json:"wall_ms"`
}

// HandSeat is a chair in one hand: who sat there (its entry in the
// table's record, and that entry's name) and how the hand went for it.
type HandSeat struct {
	Chair  int      `json:"chair"`
	Entry  int      `json:"entry"`
	Name   string   `json:"name"`
	Start  int      `json:"start"`
	Stack  int      `json:"stack"`         // after the hand, before any rebuy
	Off    int      `json:"off,omitempty"` // its chips off the table as it was played (Entry.Off)
	Put    int      `json:"put"`
	Won    int      `json:"won"`
	Folded bool     `json:"folded"`
	AllIn  bool     `json:"allIn"`
	Cards  []string `json:"cards"`
}

// handLine is a finished hand as a hand-log line; name is an entry's name.
func handLine(session string, table int, r HandRecord, name func(entry int) string) HandLine {
	h := r.Ring
	l := HandLine{V: Version, Session: session, Table: table, Hand: r.Hand, Button: h.Button, Blinds: Blinds(h),
		Board: Cards(h.Board()), Showdown: h.Showdown(), Events: Events(h)}
	l.Pots, l.Returned = Pots(h)
	off := func(c int) int {
		if c < len(r.Off) {
			return r.Off[c]
		}
		return 0
	}
	if l.Pots == nil {
		l.Pots = []Pot{}
	}
	won := h.Won()
	for c, s := range h.Seats {
		l.Seats = append(l.Seats, HandSeat{Chair: c, Entry: r.Seated[c], Name: name(r.Seated[c]), Start: Start(h, c),
			Stack: s.Stack, Off: off(c), Put: s.Put, Won: won[c], Folded: s.Folded, AllIn: s.AllIn, Cards: Cards(s.Hole[:])})
	}
	return l
}

// Sink is where a session's plan, records and hand log go. A table's
// goroutine calls Record and Hands for its own table only, so a sink may
// take calls for different tables at once. Hands comes before the Record
// that counts those hands: a record saying N hands means the log holds
// hands 1 to N.
type Sink interface {
	Plan(p Plan) error
	Hands(table int, lines []HandLine) error
	Record(r TableRecord) error
}

// Dir is a Sink in a local directory: plan.json, tables/<t>.json (each
// record replacing the last, by rename, so a reader never sees half of
// one) and hands/<t>.jsonl, a line a hand. A directory holds one session:
// Plan refuses one with anything in it, and leaves what is there alone.
// Making tables/ is the claim: of two sessions starting into one empty
// directory at once, only the one that makes it goes on.
type Dir string

// planChecked runs between Plan's emptiness check and its claim; a test
// holds every caller there to make them race.
var planChecked = func() {}

func (d Dir) Plan(p Plan) error {
	if err := os.MkdirAll(string(d), 0o755); err != nil {
		return err
	}
	used := fmt.Errorf("session: %s is not empty; a session needs a directory of its own", d)
	if in, err := os.ReadDir(string(d)); err != nil {
		return err
	} else if len(in) > 0 {
		return used
	}
	planChecked()
	if err := os.Mkdir(filepath.Join(string(d), "tables"), 0o755); errors.Is(err, fs.ErrExist) {
		return used
	} else if err != nil {
		return err
	}
	if err := os.Mkdir(filepath.Join(string(d), "hands"), 0o755); err != nil {
		return err
	}
	return replace(filepath.Join(string(d), "plan.json"), p.JSON())
}

func (d Dir) Record(r TableRecord) error {
	b, err := recordJSON(r)
	if err != nil {
		return err
	}
	return replace(filepath.Join(string(d), "tables", fmt.Sprintf("%d.json", r.Table)), b)
}

func (d Dir) Hands(table int, lines []HandLine) error {
	if len(lines) == 0 {
		return nil
	}
	b, err := handsJSONL(lines)
	if err != nil {
		return err
	}
	f, err := os.OpenFile(filepath.Join(string(d), "hands", fmt.Sprintf("%d.jsonl", table)), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	if _, err := f.Write(b); err != nil {
		f.Close()
		return err
	}
	return f.Close()
}

// Result writes the session's merged result, result.json.
func (d Dir) Result(m SessionResult) error {
	b, err := resultJSON(m)
	if err != nil {
		return err
	}
	return replace(filepath.Join(string(d), "result.json"), b)
}

// recordJSON, handsJSONL and resultJSON are the bytes of tables/<t>.json,
// of the lines added to hands/<t>.jsonl, and of result.json. Every sink
// writes these same bytes.
func recordJSON(r TableRecord) ([]byte, error) {
	b, err := json.Marshal(r)
	if err != nil {
		return nil, err
	}
	return append(b, '\n'), nil
}

func handsJSONL(lines []HandLine) ([]byte, error) {
	var b []byte
	for _, l := range lines {
		j, err := json.Marshal(l)
		if err != nil {
			return nil, err
		}
		b = append(append(b, j...), '\n')
	}
	return b, nil
}

func resultJSON(m SessionResult) ([]byte, error) {
	b, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return nil, err
	}
	return append(b, '\n'), nil
}

// replace writes path whole: a temporary file beside it, renamed over it.
func replace(path string, b []byte) error {
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, b, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

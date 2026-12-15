// Command sessionplan draws a session's plan from a request on stdin and
// writes the plan's JSON (Plan.JSON) to stdout: the exact bytes whose
// SHA-256 is the session's plan_sha. The league server queues a session
// with it, so the plan is drawn in one place, by the same code the
// session job checks it with.
//
// The request is one JSON object, and nothing after it:
//
//	{"session": "s-1", "owner": "github:1", "tables": 8, "memory_bytes": 17179869184,
//	 "hands": 0, "seed": "0",
//	 "challenger": {"name": "Mine", "module_sha": "<hex>", "data_sha": "<hex>", "data_bytes": 1024},
//	 "pool": [{"name": "Badger", "module_sha": "<hex>", "data_sha": "<hex>", "data_bytes": 600,
//	           "peak_bytes": 41943040}, ...]}
//
// tables is the most tables wanted; the plan has as many of them as fit in
// memory_bytes, the job's memory (session.Tables), with each seat at its
// reservation from its peak_bytes (0 or none: never measured): the
// challenger's from its peak at its check (session.ChallengerReserve), each
// defender's from the most it was seen to use (session.Reserve). The
// data, data_bytes for each data sha, counts against the memory too. seed
// is a decimal string; "0" or none draws one. hands caps each table (0 or
// none: the plan's own cap). It exits 1, saying why on stderr, on a
// request it refuses.
//
// With "open": true it draws an open plan (session.OpenPlan): tables
// played by number until the session stops them, so tables, memory_bytes
// and hands must be 0; each seat's reservation is as above.
//
// With -draw n it reads a plan and writes its first n tables' chairs, as
// the job draws them (for a check of the draw from outside Go).
//
// With -sha it reads a plan instead, as the session job reads the plan in
// a plan message (no field it does not know), and writes the sha the job
// signs with: so a plan, however encoded, can be checked against the
// plan_sha it was queued with.
package main

import (
	"bytes"
	"crypto/rand"
	"encoding/binary"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"regexp"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// request is what the league server asks for.
type request struct {
	Session    string `json:"session"`
	Owner      string `json:"owner"`
	Tables     int    `json:"tables"`
	Memory     uint64 `json:"memory_bytes"`
	Hands      int    `json:"hands"`
	Open       bool   `json:"open,omitempty"`
	Seed       uint64 `json:"seed,string"`
	Challenger seat   `json:"challenger"`
	Pool       []seat `json:"pool"`
	League     int    `json:"league,omitempty"`
}

// seat is a bot in the request: an entrant, the size of its data, and its
// peak memory as measured (0: never).
type seat struct {
	Name      string `json:"name"`
	Module    string `json:"module_sha"`
	Data      string `json:"data_sha"`
	DataBytes uint64 `json:"data_bytes"`
	Peak      uint64 `json:"peak_bytes"`
	Account   string `json:"account,omitempty"`
	Version   int    `json:"version,omitempty"`
}

var (
	sessionID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$`)
	sha256Hex = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

func main() {
	sha := flag.Bool("sha", false, "read a plan and write its sha, as the session job computes it")
	tables := flag.Int("draw", 0, "read a plan and write its first n tables' chairs (Plan.Draw), as the session job seats them")
	flag.Parse()
	do := run
	if *sha {
		do = planSHA
	}
	if *tables > 0 {
		do = func(in io.Reader, out io.Writer) error { return planDraw(in, out, *tables) }
	}
	if err := do(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(in io.Reader, out io.Writer) error {
	var r request
	if err := decode(in, &r); err != nil {
		return fmt.Errorf("sessionplan: the request: %w", err)
	}
	p, err := plan(r)
	if err != nil {
		return err
	}
	_, err = out.Write(p.JSON())
	return err
}

// planDraw reads a plan as the session job does and writes, as one JSON
// list, the chairs of its tables 0 to n-1 (each a list of pool indices, -1
// the challenger), as the job draws them.
func planDraw(in io.Reader, out io.Writer, n int) error {
	var p session.Plan
	if err := decode(in, &p); err != nil {
		return fmt.Errorf("sessionplan: the plan: %w", err)
	}
	seats := [][]int{}
	for t := range n {
		seats = append(seats, p.Draw(t).Seats)
	}
	return json.NewEncoder(out).Encode(seats)
}

// planSHA reads a plan as the session job does and writes its sha.
func planSHA(in io.Reader, out io.Writer) error {
	var p session.Plan
	if err := decode(in, &p); err != nil {
		return fmt.Errorf("sessionplan: the plan: %w", err)
	}
	_, err := fmt.Fprintln(out, p.SHA())
	return err
}

// decode reads one JSON object into v, refusing a field v does not have
// and anything after the object.
func decode(in io.Reader, v any) error {
	b, err := io.ReadAll(in)
	if err != nil {
		return err
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err := d.Decode(v); err != nil {
		return err
	}
	if d.More() {
		return fmt.Errorf("something after its object")
	}
	return nil
}

// plan checks the request and draws its plan.
func plan(r request) (session.Plan, error) {
	if !sessionID.MatchString(r.Session) {
		return session.Plan{}, fmt.Errorf("sessionplan: a session id is 1 to 100 of A-Z a-z 0-9 . _ -, starting with a letter or digit: %q", r.Session)
	}
	if r.Hands < 0 {
		return session.Plan{}, fmt.Errorf("sessionplan: hands %d", r.Hands)
	}
	if r.Open && (r.Tables != 0 || r.Memory != 0 || r.Hands != 0) {
		return session.Plan{}, fmt.Errorf("sessionplan: an open plan has no tables, memory or hands of its own")
	}
	if r.League != 0 && !r.Open {
		return session.Plan{}, fmt.Errorf("sessionplan: a pool with a league is drawn only for an open plan")
	}
	data := map[string]uint64{}
	for _, e := range append([]seat{r.Challenger}, r.Pool...) {
		if !sha256Hex.MatchString(e.Module) || (e.Data != "" && !sha256Hex.MatchString(e.Data)) {
			return session.Plan{}, fmt.Errorf("sessionplan: %q: a module or data sha is 64 lowercase hex digits", e.Name)
		}
		if e.Data != "" {
			data[e.Data] = max(data[e.Data], e.DataBytes)
		}
	}
	staged := uint64(0)
	for _, b := range data {
		staged += b
	}
	challenger := session.Entrant{Name: r.Challenger.Name, Module: r.Challenger.Module, Data: r.Challenger.Data,
		Memory: session.ChallengerReserve(r.Challenger.Peak, r.Challenger.DataBytes), DataBytes: r.Challenger.DataBytes}
	var pool []session.Entrant
	var reserved []uint64
	for _, e := range r.Pool {
		memory := session.Reserve(e.Peak, e.DataBytes)
		pool = append(pool, session.Entrant{Name: e.Name, Module: e.Module, Data: e.Data, Memory: memory, DataBytes: e.DataBytes,
			Account: e.Account, Version: e.Version})
		reserved = append(reserved, memory)
	}
	tables := 0
	if !r.Open {
		var err error
		if tables, err = session.Tables(r.Memory, staged, r.Tables, challenger.Memory, reserved); err != nil {
			return session.Plan{}, fmt.Errorf("sessionplan: %w", err)
		}
	}
	for r.Seed == 0 {
		var b [8]byte
		if _, err := rand.Read(b[:]); err != nil {
			return session.Plan{}, err
		}
		r.Seed = binary.BigEndian.Uint64(b[:])
	}
	draw := func() (session.Plan, error) { return session.NewPlan(r.Session, r.Seed, tables, challenger, pool) }
	if r.Open {
		draw = func() (session.Plan, error) { return session.OpenPlan(r.Session, r.Seed, challenger, pool, r.League) }
	}
	p, err := draw()
	if err != nil {
		return session.Plan{}, err
	}
	p.Owner = r.Owner
	if r.Hands > 0 {
		p.HandCap = r.Hands
	}
	if err := p.Check(); err != nil { // again, with its owner
		return session.Plan{}, err
	}
	return p, nil
}

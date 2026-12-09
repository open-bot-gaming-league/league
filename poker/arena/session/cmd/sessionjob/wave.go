package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strconv"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/arena/storage"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// objects is the run bucket and the bots' buckets: small objects read
// whole, and files downloaded.
type objects interface {
	files
	Read(ctx context.Context, bucket, name string, max int64) ([]byte, error)
}

// request is a session's run request, as the queue files it at
// sessions/<session>/request.json in the run bucket: an open plan, the
// sha the queue stored for it, and where each of its modules and data
// directories is. The secret is its own object beside it.
type request struct {
	V       int                          `json:"v"`
	Plan    json.RawMessage              `json:"plan"`
	PlanSHA string                       `json:"plan_sha"`
	Modules map[string]string            `json:"modules"` // module sha -> gs://bucket/object
	Data    map[string]map[string]string `json:"data"`    // data sha -> its files, path -> gs://bucket/object
	Native  map[string]string            `json:"native"`  // the challenger's module sha -> its artifact, made by the league (none: compiled)
}

const (
	maxRequest = 16 << 20
	maxSecret  = 4 << 10
	// stopRead bounds one read of the stop marker: a read that fails or
	// takes longer is a "no", and the Deadline still stops the tables.
	stopRead = 3 * time.Second
)

// wave is one task of one execution of a session's job: a wave of tables
// numbered first .. first+tables-1, perTask to a task, this task's by its
// index, played until the stop marker is written or the deadline.
type wave struct {
	files     objects
	records   session.Publisher
	bucket    string // the run bucket
	session   string
	first     int
	tables    int
	perTask   int
	task      int    // CLOUD_RUN_TASK_INDEX
	attempt   int    // CLOUD_RUN_TASK_ATTEMPT + 1
	execution string // CLOUD_RUN_EXECUTION
	deadline  time.Time
	memory    map[string]uint64 // OBGL_SESSION_MEMORY: a bot's reservation raised since the plan, by name
	work      string
	native    string    // OBGL_SESSION_NATIVE: the image's precompiled house modules ("": none)
	up        time.Time // when the task's process started
	now       func() time.Time
	log       *slog.Logger
}

// numbers is this task's tables: perTask of the wave's, by task index;
// none for a task past the wave's last table.
func (w wave) numbers() []int {
	var n []int
	for t := w.first + w.task*w.perTask; t < w.first+w.tables && t < w.first+(w.task+1)*w.perTask; t++ {
		n = append(n, t)
	}
	return n
}

func (w wave) object(name string) string { return "sessions/" + w.session + "/" + name }

// play plays this task's tables of the session to their last records: it
// reads the request and the secret, fetches the bots its tables seat,
// and plays the tables until the stop marker is there, the deadline, or
// ctx's end. It does not merge or publish a result: the session worker
// does, over every table of every wave.
func (w wave) play(ctx context.Context) error {
	n := w.numbers()
	log := w.log.With("session", w.session, "execution", w.execution, "task", w.task)
	if len(n) == 0 {
		log.Info("no tables for this task", "first", w.first, "tables", w.tables, "per_task", w.perTask)
		return nil
	}
	if !w.now().Before(w.deadline) {
		log.Info("started after its deadline: plays nothing", "deadline", w.deadline.UTC().Format(time.RFC3339))
		return nil
	}
	req, p, err := w.request(ctx)
	if err != nil {
		return err
	}
	secret, err := w.files.Read(ctx, w.bucket, w.object("secret"), maxSecret)
	if err != nil {
		return fmt.Errorf("sessionjob: the session's secret: %w", err)
	}
	if len(bytes.TrimSpace(secret)) == 0 {
		return fmt.Errorf("sessionjob: the session's secret is empty")
	}
	if err := raised(p, w.memory); err != nil {
		return err
	}
	sink, err := session.NewPubSub(ctx, w.records, string(secret),
		session.Execution{Attempt: w.attempt, Started: w.now(), Name: w.execution + "/" + strconv.Itoa(w.task)})
	if err != nil {
		return err
	}
	if err := sink.Filed(p); err != nil {
		return err
	}
	// Each table's loading record before its bots come down, so the
	// session hears of it while they do (the fetch takes tens of seconds).
	loaded := w.now()
	for _, t := range n {
		if err := sink.Record(session.Loading(p, t, w.up, loaded)); err != nil {
			return err
		}
	}
	// A session already stopped fetches nothing: its tables end at once,
	// each with its last record (no hands), as a stop at the table does.
	// A fetch that fails fails each table, with its last record too, so
	// no table is left loading.
	stop := w.stop(ctx, log)
	stopped := stop()
	var mods map[string]*session.Module
	var fetched error
	if !stopped {
		need := seated(p, n) // only the bots these tables seat come down
		log.Info("tables", "tables", n, "bots", len(need), "deadline", w.deadline.UTC().Format(time.RFC3339))
		mods, fetched = fetch(ctx, fetcher{files: w.files, work: w.work, native: w.native, now: w.now, log: log}, req.Modules, req.Data, req.Native, need, p.Challenger.Name)
	}
	var ready time.Time // only once the bots are down and loaded: a stopped or failed fetch has none
	if !stopped && fetched == nil {
		ready = w.now()
	}
	seat := func(_ int, e session.Entrant) (sdk.Bot, error) {
		if fetched != nil {
			return nil, fetched
		}
		memory := e.Memory
		if m, ok := w.memory[e.Name]; ok {
			memory = m
		}
		return mods[e.Name].StartWithin(memory)
	}
	recs, err := session.RunTables(ctx, p, n, session.Options{Seat: seat, Sink: sink,
		Stop: func() bool { return stopped || stop() }, Deadline: w.deadline, EndOnOutgrowth: true,
		Loaded: loaded, Up: w.up, Ready: ready})
	for _, r := range recs {
		log.Info("table", "table", r.Table, "hands", r.Hands, "stop", r.Stop, "seats_ms", r.Wall.LoadMS)
	}
	if err := errors.Join(err, fetched); err != nil {
		return err
	}
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("sessionjob: stopped from outside: %w", err)
	}
	return nil
}

// raised checks the reservations raised since the plan (memory, by bot
// name): each is a bot of the plan's, raised (not lowered) from its
// plan's (a whole seat if it has none), and within a seat's memory limit.
func raised(p session.Plan, memory map[string]uint64) error {
	plan := map[string]uint64{p.Challenger.Name: p.Challenger.Memory}
	for _, e := range p.Pool {
		plan[e.Name] = e.Memory
	}
	for name, m := range memory {
		was, ok := plan[name]
		if was == 0 {
			was = p.Limits.MemoryBytes // no reservation: seated with a whole seat
		}
		switch {
		case !ok:
			return fmt.Errorf("sessionjob: OBGL_SESSION_MEMORY names %q, no bot of the plan's", name)
		case m < was || m > p.Limits.MemoryBytes:
			return fmt.Errorf("sessionjob: OBGL_SESSION_MEMORY gives %s %d bytes: its plan reserves %d, a seat holds at most %d",
				name, m, was, p.Limits.MemoryBytes)
		}
	}
	return nil
}

// seated is the challenger and every pool bot the tables numbered n seat.
func seated(p session.Plan, n []int) []session.Entrant {
	need, seen := []session.Entrant{p.Challenger}, map[int]bool{}
	for _, t := range n {
		for _, e := range session.DrawTable(p.Seed, t, len(p.Pool)).Seats {
			if e >= 0 && !seen[e] {
				seen[e] = true
				need = append(need, p.Pool[e])
			}
		}
	}
	return need
}

// request reads and checks the session's run request: an open plan for
// this session, whose sha is the queue's.
func (w wave) request(ctx context.Context) (request, session.Plan, error) {
	var req request
	var p session.Plan
	b, err := w.files.Read(ctx, w.bucket, w.object("request.json"), maxRequest)
	if err != nil {
		return req, p, fmt.Errorf("sessionjob: the run request: %w", err)
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err := d.Decode(&req); err != nil {
		return req, p, fmt.Errorf("sessionjob: the run request: %w", err)
	}
	if req.V != 1 || len(req.Plan) == 0 {
		return req, p, fmt.Errorf("sessionjob: the run request: version %d, plan given %v", req.V, len(req.Plan) > 0)
	}
	d = json.NewDecoder(bytes.NewReader(req.Plan))
	d.DisallowUnknownFields()
	if err := d.Decode(&p); err != nil {
		return req, p, fmt.Errorf("sessionjob: the run request's plan: %w", err)
	}
	switch {
	case p.Session != w.session:
		return req, p, fmt.Errorf("sessionjob: the run request is for session %q, this task for %q", p.Session, w.session)
	case p.SHA() != req.PlanSHA:
		return req, p, fmt.Errorf("sessionjob: the run request's plan has sha %s, the queue's %q", p.SHA(), req.PlanSHA)
	case p.Tables != 0:
		return req, p, fmt.Errorf("sessionjob: the run request's plan is a fixed one of %d tables, not an open one", p.Tables)
	}
	if err := p.Check(); err != nil {
		return req, p, fmt.Errorf("sessionjob: the run request: %w", err)
	}
	return req, p, nil
}

// stop is whether the session's stop marker is there. A read that fails
// is a "no", logged: the deadline stops the tables in the end.
func (w wave) stop(ctx context.Context, log *slog.Logger) func() bool {
	return func() bool {
		rctx, cancel := context.WithTimeout(ctx, stopRead)
		defer cancel()
		_, err := w.files.Read(rctx, w.bucket, w.object("stop"), 1<<10)
		switch {
		case err == nil:
			return true
		case !errors.Is(err, storage.ErrNotFound) && ctx.Err() == nil:
			log.Warn("stop marker not read", "err", err.Error())
		}
		return false
	}
}

// waveFromEnv is the task the environment describes, and whether it
// describes one (OBGL_SESSION_ID is set).
func waveFromEnv(env func(string) string) (wave, bool, error) {
	w := wave{session: env("OBGL_SESSION_ID"), bucket: env("OBGL_SESSION_RUN_BUCKET"), execution: env("CLOUD_RUN_EXECUTION")}
	if w.session == "" {
		return w, false, nil
	}
	if w.bucket == "" || strings.ContainsAny(w.session, "/\n") {
		return w, true, fmt.Errorf("sessionjob: set OBGL_SESSION_RUN_BUCKET, and an OBGL_SESSION_ID with no / in it")
	}
	ints := []struct {
		name string
		to   *int
		lo   int
	}{{"OBGL_SESSION_FIRST", &w.first, 0}, {"OBGL_SESSION_TABLES", &w.tables, 1}, {"OBGL_SESSION_PER_TASK", &w.perTask, 1},
		{"CLOUD_RUN_TASK_INDEX", &w.task, 0}, {"CLOUD_RUN_TASK_ATTEMPT", &w.attempt, 0}}
	for _, v := range ints {
		s := env(v.name)
		if s == "" && strings.HasPrefix(v.name, "CLOUD_RUN_") {
			s = "0" // run by hand, outside Cloud Run
		}
		n, err := strconv.Atoi(s)
		if err != nil || n < v.lo {
			return w, true, fmt.Errorf("sessionjob: %s must be a whole number from %d, got %q", v.name, v.lo, s)
		}
		*v.to = n
	}
	w.attempt++
	if w.execution == "" {
		w.execution = "local"
	}
	d, err := strconv.ParseInt(env("OBGL_SESSION_DEADLINE"), 10, 64)
	if err != nil || d <= 0 {
		return w, true, fmt.Errorf("sessionjob: OBGL_SESSION_DEADLINE must be a Unix time in seconds, got %q", env("OBGL_SESSION_DEADLINE"))
	}
	w.deadline = time.Unix(d, 0)
	if s := env("OBGL_SESSION_MEMORY"); s != "" {
		if err := json.Unmarshal([]byte(s), &w.memory); err != nil {
			return w, true, fmt.Errorf("sessionjob: OBGL_SESSION_MEMORY must be a JSON object of bot names to bytes: %w", err)
		}
	}
	return w, true, nil
}

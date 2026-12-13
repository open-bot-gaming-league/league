package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/pubsub"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/arena/storage"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// planMessage is a queued session: its plan, its secret, and where each
// of its modules and data directories is. The paths and the secret sit
// beside the plan, so they are not in the plan's sha.
type planMessage struct {
	V       int                          `json:"v"`
	Plan    json.RawMessage              `json:"plan"`
	Secret  string                       `json:"secret"`
	Modules map[string]string            `json:"modules"` // module sha -> gs://bucket/object
	Data    map[string]map[string]string `json:"data"`    // data sha -> its files, path -> gs://bucket/object
	Native  map[string]string            `json:"native"`  // the challenger's module sha -> its artifact, made by the league (none: compiled)
}

// plans is the subscription a job takes its plan from.
type plans interface {
	Pull(ctx context.Context, max int) ([]pubsub.Received, error)
	Ack(ctx context.Context, ackIDs ...string) error
	Lease(ctx context.Context, seconds int, ackIDs ...string) error
}

// files is where the bots' modules and data come from.
type files interface {
	Download(ctx context.Context, bucket, name, path string) error
}

type config struct {
	plans   plans
	records session.Publisher
	files   files
	work    string        // where modules and data are written
	native  string        // OBGL_SESSION_NATIVE: the image's precompiled house modules ("": none)
	wait    time.Duration // for a plan, before giving up with none
	lease   int           // seconds of each lease on the plan
	every   time.Duration // how often the lease is renewed
	up      time.Time     // when the job's process started
	now     func() time.Time
	log     *slog.Logger
}

// errNoPlan is a job that found no plan to play within its wait.
var errNoPlan = errors.New("sessionjob: no plan")

// job plays one queued session: it pulls one plan, holds its lease while
// it plays, publishes the session as it goes (session.PubSub) and acks the
// plan only once the result is published. If anything fails first, the
// plan is handed back for another execution, and the error returned.
func job(ctx context.Context, c config) error {
	m, err := pull(ctx, c)
	if err != nil {
		return err
	}
	lctx, stop := context.WithCancel(context.WithoutCancel(ctx))
	kept := make(chan struct{})
	go func() { defer close(kept); keep(lctx, c, m.AckID) }()
	err = play(ctx, c, m)
	stop()
	<-kept
	// Acking and handing back outlive a cancelled ctx: the result may be out.
	bg, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Minute)
	defer cancel()
	if err != nil {
		if lerr := c.plans.Lease(bg, 0, m.AckID); lerr != nil {
			c.log.Error("plan not handed back", "err", lerr.Error())
		}
		return err
	}
	if err := c.plans.Ack(bg, m.AckID); err != nil {
		return fmt.Errorf("sessionjob: the result is published, but the plan is not acked: %w", err)
	}
	return nil
}

// pull waits up to c.wait for one plan, a pull held open included; it
// leases what it gets at once.
func pull(ctx context.Context, c config) (pubsub.Received, error) {
	until := c.now().Add(c.wait)
	waiting, stop := context.WithDeadline(ctx, until)
	defer stop()
	for {
		ms, err := c.plans.Pull(waiting, 1)
		if err != nil && waiting.Err() != nil && ctx.Err() == nil {
			return pubsub.Received{}, errNoPlan
		}
		if err != nil {
			return pubsub.Received{}, err
		}
		if len(ms) > 0 {
			m := ms[0]
			for _, extra := range ms[1:] { // asked for one; hand back any more
				c.plans.Lease(ctx, 0, extra.AckID)
			}
			if err := c.plans.Lease(ctx, c.lease, m.AckID); err != nil {
				c.log.Warn("first lease", "err", err.Error())
			}
			return m, nil
		}
		if !c.now().Before(until) {
			return pubsub.Received{}, errNoPlan
		}
		select {
		case <-waiting.Done():
			if ctx.Err() != nil {
				return pubsub.Received{}, ctx.Err()
			}
			return pubsub.Received{}, errNoPlan
		case <-time.After(time.Second):
		}
	}
}

// keep renews the plan's lease every c.every until ctx ends.
func keep(ctx context.Context, c config, ackID string) {
	t := time.NewTicker(c.every)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
		if err := c.plans.Lease(ctx, c.lease, ackID); err != nil && ctx.Err() == nil {
			c.log.Warn("lease not renewed", "err", err.Error())
		}
	}
}

// decode reads a plan message: the plan must decode with no field left
// over, and its sha must be the plan_sha the queue stored with it (the
// message's attribute), so that the plan echoed, and its sha, are the
// plan queued.
func decode(m pubsub.Received) (planMessage, session.Plan, error) {
	var pm planMessage
	var p session.Plan
	d := json.NewDecoder(bytes.NewReader(m.Data))
	d.DisallowUnknownFields()
	if err := d.Decode(&pm); err != nil {
		return pm, p, fmt.Errorf("sessionjob: plan message %s: %w", m.ID, err)
	}
	if pm.V != 1 || pm.Secret == "" || len(pm.Plan) == 0 {
		return pm, p, fmt.Errorf("sessionjob: plan message %s: version %d, secret given %v, plan given %v", m.ID, pm.V, pm.Secret != "", len(pm.Plan) > 0)
	}
	d = json.NewDecoder(bytes.NewReader(pm.Plan))
	d.DisallowUnknownFields()
	if err := d.Decode(&p); err != nil {
		return pm, p, fmt.Errorf("sessionjob: plan message %s's plan: %w", m.ID, err)
	}
	if sha := m.Attributes["plan_sha"]; sha != p.SHA() {
		return pm, p, fmt.Errorf("sessionjob: plan message %s: the plan's sha is %s, the queue's %q", m.ID, p.SHA(), sha)
	}
	if s := m.Attributes["session"]; s != p.Session {
		return pm, p, fmt.Errorf("sessionjob: plan message %s is for session %q, its plan for %q", m.ID, s, p.Session)
	}
	if err := p.Check(); err != nil { // before any module is fetched
		return pm, p, fmt.Errorf("sessionjob: plan message %s: %w", m.ID, err)
	}
	if p.Tables == 0 { // a queued plan is a fixed one: an open plan's tables are started another way
		return pm, p, fmt.Errorf("sessionjob: plan message %s: an open plan, which this job does not play", m.ID)
	}
	return pm, p, nil
}

// play plays the plan in m to its published result.
func play(ctx context.Context, c config, m pubsub.Received) error {
	pm, p, err := decode(m)
	if err != nil {
		return err
	}
	run := session.Execution{Attempt: max(1, m.DeliveryAttempt), Started: c.now()}
	log := c.log.With("session", p.Session, "attempt", run.Attempt)
	log.Info("plan", "plan_sha", p.SHA(), "tables", p.Tables, "hand_cap", p.HandCap)
	mods, err := fetch(ctx, fetcher{files: c.files, work: c.work, native: c.native, now: c.now, log: log}, pm.Modules, pm.Data, pm.Native,
		append([]session.Entrant{p.Challenger}, p.Pool...), p.Challenger.Name)
	if err != nil {
		return err
	}
	ready := c.now()
	sink, err := session.NewPubSub(ctx, c.records, pm.Secret, run)
	if err != nil {
		return err
	}
	seat := func(_ int, e session.Entrant) (sdk.Bot, error) { return mods[e.Name].StartWithin(e.Memory) }
	recs, err := session.Run(ctx, p, session.Options{Seat: seat, Sink: sink, Up: c.up, Ready: ready})
	if err != nil {
		return err
	}
	if err := ctx.Err(); err != nil {
		// The tables stopped early ("host"): the session is not played,
		// so it is not published as if it were, but played again.
		return fmt.Errorf("sessionjob: stopped before the session ended: %w", err)
	}
	res, err := session.Merge(p, recs)
	if err != nil {
		return err
	}
	if err := sink.Result(res); err != nil {
		return err
	}
	log.Info("result", "hands", res.Hands, "bb100", res.BB100)
	return nil
}

// fetcher is what fetch needs: where the files are, where they go, the
// image's precompiled house modules, and a clock for the log.
type fetcher struct {
	files  files
	work   string
	native string // OBGL_SESSION_NATIVE: the image's artifacts (session.LoadTrusted); "" compiles every house module
	now    func() time.Time
	log    *slog.Logger
}

// fetch loads each entrant's bot from where the plan message says its
// files are (session.Fetcher: each sha once, a module or data whose sha is
// not the entrant's refused before anything compiles, the modules compiled
// at once). A house module the image precompiled (one with its artifact in
// c.native) loads from that. The coach's bot (the entrant named coach)
// never loads the image's artifacts: it loads from the artifact the league
// made of its module when it checked it, if native gives one for its
// module sha at its module's place with ".native" added
// (bot_files.native_key), and is compiled from its wasm if not, or if that
// artifact does not come down or is not for this module, this wasmtime and
// this target (the stale artifact's header is logged).
func fetch(ctx context.Context, c fetcher, modules map[string]string, data map[string]map[string]string,
	native map[string]string, entrants []session.Entrant, coach string) (map[string]*session.Module, error) {
	wants := make([]session.Want, len(entrants))
	for i, e := range entrants {
		w := session.Want{Entrant: e, Image: e.Name != coach}
		var ok bool
		if w.From.Module, ok = modules[e.Module]; !ok {
			return nil, fmt.Errorf("sessionjob: %s's module: the plan message gives no place for %s", e.Name, e.Module)
		}
		if e.Data != "" {
			if w.From.Data = data[e.Data]; len(w.From.Data) == 0 {
				return nil, fmt.Errorf("sessionjob: %s's data: the plan message gives no files for %s", e.Name, e.Data)
			}
		}
		switch at := native[e.Module]; {
		case w.Image || at == "":
		case at != w.From.Module+".native":
			c.log.Warn("the coach's artifact is not beside its module, so the bot is compiled", "name", e.Name, "module", e.Module,
				"artifact", at)
		default:
			w.From.Native = at
		}
		wants[i] = w
	}
	f := session.Fetcher{Source: gsSource{c.files}, Work: c.work, Image: c.native, Now: c.now, Log: c.log}
	mods := map[string]*session.Module{}
	for i, l := range f.Fetch(ctx, wants) {
		if l.Err != nil {
			return nil, fmt.Errorf("sessionjob: %w", l.Err)
		}
		mods[entrants[i].Name] = l.Module
	}
	return mods, nil
}

// gsSource fetches gs://bucket/object places from the bucket.
type gsSource struct{ files files }

func (s gsSource) Fetch(ctx context.Context, gs, path string) error {
	bucket, name, err := storage.Split(gs)
	if err != nil {
		return err
	}
	return s.files.Download(ctx, bucket, name, path)
}

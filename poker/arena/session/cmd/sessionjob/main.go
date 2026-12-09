// Command sessionjob plays one queued session in the cloud, as a Cloud
// Run job's task: it pulls one plan message from a Pub/Sub subscription,
// fetches the session's bot modules and data from Cloud Storage, plays the
// session, and publishes its plan, records, hand log and result to a
// topic, signed with the session's secret (session.PubSub). It acks the
// plan only once the result is published, renewing its lease while it
// plays, so a plan whose run dies is delivered again. With
// $PUBSUB_EMULATOR_HOST and $STORAGE_EMULATOR_HOST it uses the emulators.
//
// Its environment:
//
//	GOOGLE_CLOUD_PROJECT    the project of the subscription and the topic
//	OBGL_SESSION_PLANS      the subscription the plans come from
//	OBGL_SESSION_RECORDS    the topic the session is published to
//	OBGL_SESSION_WAIT       how long to wait for a plan (a Go duration; 2m)
//	OBGL_SESSION_LEASE      seconds of each lease on the plan (60; renewed at a third of it)
//	OBGL_SESSION_WORK       where modules and data are written (a temporary directory)
//	OBGL_SESSION_NATIVE     the image's precompiled house modules (ringtable precompile): a
//	                        module with its artifact there loads from it; optional
//
// A plan message's data is {"v": 1, "plan": <the plan>, "secret": ...,
// "modules": {sha: gs://...}, "data": {sha: {path: gs://...}}}: each data
// sha's files, each at its path in the bot's data folder. It has the
// attributes session and plan_sha, the sha the queue stored; a plan whose
// own sha is not that one is handed back, and dead-letters in the end.
//
// The run's attempt is the plan message's delivery attempt, which
// Pub/Sub gives only on a subscription with a dead-letter policy: without
// one, every run is attempt 1, and readers tell runs apart by their start.
//
// It exits 0 when it published a result or found no plan, 1 otherwise.
// Run it from anywhere; the bots it plays come from the plan.
//
// With OBGL_SESSION_ID set it plays one task of a wave of a session's
// tables instead (wave.go): an open plan whose run request and secret
// are in the run bucket, at sessions/<session>/request.json and
// sessions/<session>/secret, played until sessions/<session>/stop is
// there (read every 2 s) or the deadline. It publishes each table's
// records and hand log to OBGL_SESSION_RECORDS, and no result: the
// session worker merges the tables of every wave. Its environment, besides
// GOOGLE_CLOUD_PROJECT, OBGL_SESSION_RECORDS and OBGL_SESSION_WORK:
//
//	OBGL_SESSION_RUN_BUCKET  the run bucket
//	OBGL_SESSION_ID          the session
//	OBGL_SESSION_FIRST       the wave's first table number
//	OBGL_SESSION_TABLES      how many tables the wave has
//	OBGL_SESSION_PER_TASK    how many of them each task plays
//	OBGL_SESSION_DEADLINE    when every table stops, a Unix time in seconds
//	OBGL_SESSION_MEMORY      reservations raised since the plan: a JSON object, bot name -> bytes
//	                         (a bot that outgrew its own); optional
//	CLOUD_RUN_TASK_INDEX, CLOUD_RUN_TASK_ATTEMPT, CLOUD_RUN_EXECUTION (Cloud Run's)
//
// Task i plays tables first+i*per_task, up to per_task of them and none
// past the wave's last. It exits 0 when its tables have ended, whatever
// their stop, and 1 when it could not play them or was stopped from
// outside (SIGTERM: a cancelled execution).
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/pubsub"
	"github.com/open-bot-gaming-league/league/poker/arena/storage"
)

func main() {
	log := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	if err := run(log, time.Now()); err != nil {
		log.Error("sessionjob", "err", err.Error())
		os.Exit(1)
	}
}

func run(log *slog.Logger, up time.Time) error {
	env := func(k, def string) string {
		if v := os.Getenv(k); v != "" {
			return v
		}
		return def
	}
	w, isWave, err := waveFromEnv(os.Getenv)
	if err != nil {
		return err
	}
	project, plans, records := os.Getenv("GOOGLE_CLOUD_PROJECT"), os.Getenv("OBGL_SESSION_PLANS"), os.Getenv("OBGL_SESSION_RECORDS")
	if project == "" || records == "" || plans == "" && !isWave {
		return fmt.Errorf("sessionjob: set GOOGLE_CLOUD_PROJECT, OBGL_SESSION_RECORDS, and OBGL_SESSION_PLANS or OBGL_SESSION_ID")
	}
	wait, err := time.ParseDuration(env("OBGL_SESSION_WAIT", "2m"))
	if err != nil {
		return fmt.Errorf("sessionjob: OBGL_SESSION_WAIT: %w", err)
	}
	lease, err := strconv.Atoi(env("OBGL_SESSION_LEASE", "60"))
	if err != nil || lease < 10 || lease > 600 {
		return fmt.Errorf("sessionjob: OBGL_SESSION_LEASE must be 10 to 600 seconds")
	}
	work := os.Getenv("OBGL_SESSION_WORK")
	if work == "" {
		if work, err = os.MkdirTemp("", "sessionjob-"); err != nil {
			return err
		}
		defer os.RemoveAll(work)
	}
	native := os.Getenv("OBGL_SESSION_NATIVE")
	if native != "" {
		if info, err := os.Stat(native); err != nil || !info.IsDir() {
			return fmt.Errorf("sessionjob: OBGL_SESSION_NATIVE %q is not a directory", native)
		}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	ps := pubsub.New(project)
	if isWave {
		w.files, w.records, w.work, w.native, w.up, w.now, w.log = storage.New(), ps.Topic(records), work, native, up, time.Now, log
		return w.play(ctx)
	}
	err = job(ctx, config{plans: ps.Subscription(plans), records: ps.Topic(records), files: storage.New(), work: work, native: native,
		wait: wait, lease: lease, every: time.Duration(lease) * time.Second / 3, up: up, now: time.Now, log: log})
	if errors.Is(err, errNoPlan) {
		log.Info("no plan", "waited", wait.String())
		return nil
	}
	return err
}

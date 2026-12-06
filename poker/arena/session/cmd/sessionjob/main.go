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
	if err := run(log); err != nil {
		log.Error("sessionjob", "err", err.Error())
		os.Exit(1)
	}
}

func run(log *slog.Logger) error {
	env := func(k, def string) string {
		if v := os.Getenv(k); v != "" {
			return v
		}
		return def
	}
	project, plans, records := os.Getenv("GOOGLE_CLOUD_PROJECT"), os.Getenv("OBGL_SESSION_PLANS"), os.Getenv("OBGL_SESSION_RECORDS")
	if project == "" || plans == "" || records == "" {
		return fmt.Errorf("sessionjob: set GOOGLE_CLOUD_PROJECT, OBGL_SESSION_PLANS and OBGL_SESSION_RECORDS")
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
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	ps := pubsub.New(project)
	err = job(ctx, config{plans: ps.Subscription(plans), records: ps.Topic(records), files: storage.New(), work: work,
		wait: wait, lease: lease, every: time.Duration(lease) * time.Second / 3, now: time.Now, log: log})
	if errors.Is(err, errNoPlan) {
		log.Info("no plan", "waited", wait.String())
		return nil
	}
	return err
}

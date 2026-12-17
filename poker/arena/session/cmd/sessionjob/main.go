// Command sessionjob plays one task of a wave of a session's tables, as
// a Cloud Run job's task (wave.go): an open plan whose run request and
// secret are in the run bucket, at sessions/<session>/request.json and
// sessions/<session>/secret, played until sessions/<session>/stop is
// there (read every 2 s) or the deadline. It fetches the bots its tables
// seat from Cloud Storage, and publishes each table's records and hand log
// to a topic, signed with the session's secret (session.PubSub), and no
// result: the session worker merges the tables of every wave. With
// $PUBSUB_EMULATOR_HOST and $STORAGE_EMULATOR_HOST it uses the emulators.
//
// Its environment:
//
//	GOOGLE_CLOUD_PROJECT     the project of the topic
//	OBGL_SESSION_RECORDS     the topic the tables are published to
//	OBGL_SESSION_RUN_BUCKET  the run bucket
//	OBGL_SESSION_ID          the session
//	OBGL_SESSION_FIRST       the wave's first table number
//	OBGL_SESSION_TABLES      how many tables the wave has
//	OBGL_SESSION_PER_TASK    how many of them each task plays
//	OBGL_SESSION_DEADLINE    when every table stops, a Unix time in seconds
//	OBGL_SESSION_MEMORY      reservations raised since the plan: a JSON object, bot name -> bytes
//	                         (a bot that outgrew its own); optional
//	OBGL_SESSION_WORK        where modules and data are written (a temporary directory)
//	OBGL_SESSION_NATIVE      the image's precompiled house modules (ringtable precompile): a
//	                         module with its artifact there loads from it; optional
//	CLOUD_RUN_TASK_INDEX, CLOUD_RUN_TASK_ATTEMPT, CLOUD_RUN_EXECUTION (Cloud Run's)
//
// Task i plays tables first+i*per_task, up to per_task of them and none
// past the wave's last. It exits 0 when its tables have ended, whatever
// their stop, and 1 when it could not play them or was stopped from
// outside (SIGTERM: a cancelled execution). Run it from anywhere; the
// bots it plays come from the request.
package main

import (
	"context"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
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
	w, err := waveFromEnv(os.Getenv)
	if err != nil {
		return err
	}
	project, records := os.Getenv("GOOGLE_CLOUD_PROJECT"), os.Getenv("OBGL_SESSION_RECORDS")
	if project == "" || records == "" {
		return fmt.Errorf("sessionjob: set GOOGLE_CLOUD_PROJECT and OBGL_SESSION_RECORDS")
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
	w.files, w.records, w.work, w.native, w.up, w.now, w.log = storage.New(), pubsub.New(project).Topic(records), work, native, up, time.Now, log
	return w.play(ctx)
}

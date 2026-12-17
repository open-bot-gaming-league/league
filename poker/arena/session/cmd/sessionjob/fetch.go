package main

import (
	"context"
	"fmt"
	"log/slog"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/arena/storage"
)

// files is where the bots' modules and data come from.
type files interface {
	Download(ctx context.Context, bucket, name, path string) error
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

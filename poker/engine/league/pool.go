package league

import (
	"errors"
	"fmt"
	"runtime/debug"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots"
)

// HousePool is the ranked pool: the league's five house bots, the three
// starters and the two trained bots, by id.
var HousePool = []string{"dove", "clam", "shark", "turtle", "ox"}

// HouseCost is each house bot's Entrant.Cost: the seconds its decisions
// took in a million-hand pair, in the sandbox (a ranked table, seed 57363,
// 2026-11-27: Dove's equity sampling makes it 18 to 80 times the others').
// Native play is faster throughout, in about the same proportions.
var HouseCost = map[string]float64{"dove": 370, "ox": 20, "turtle": 10, "shark": 7, "clam": 4.5}

// Pool is the house bots with the given ids, as entrants, run natively in
// this process: a starter bot (bots.ByName) is code in this binary, so its
// version is the runner's; a trained bot is loaded from the house-bot
// cache (sdk.LoadHouseByID; fetch it with sdk/cmd/house), its version the
// release and its files' sha256, and each pair plays a Clone of the one
// load. Call close when the tables are done.
func Pool(ids ...string) (pool []Entrant, close func() error, err error) {
	var loaded []*sdk.House
	close = func() error {
		var errs []error
		for _, h := range loaded {
			errs = append(errs, h.Close())
		}
		return errors.Join(errs...)
	}
	m := sdk.Houses()
	for _, id := range ids {
		if newBot, ok := bots.ByName[id]; ok {
			pool = append(pool, Entrant{ID: id, Name: bots.Names[id], Version: RunnerVersion(), Cost: HouseCost[id],
				New: func() (sdk.Bot, error) { return newBot(), nil }})
			continue
		}
		bot, ok := m.Bots[id]
		if !ok {
			close()
			return nil, nil, fmt.Errorf("league: no house bot %q (have %s)", id, strings.Join(HousePool, ", "))
		}
		h, err := sdk.LoadHouseByID(id)
		if err != nil {
			close()
			return nil, nil, err
		}
		loaded = append(loaded, h)
		pool = append(pool, Entrant{ID: id, Name: bot.Name, Version: HouseVersion(id), Cost: HouseCost[id],
			New: func() (sdk.Bot, error) { return h.Clone(), nil }})
	}
	return pool, close, nil
}

// HouseVersion is a trained house bot's version: the release and its
// files' sha256. "" for an id that is not one.
func HouseVersion(id string) string {
	m := sdk.Houses()
	bot, ok := m.Bots[id]
	if !ok {
		return ""
	}
	return fmt.Sprintf("%s %s@sha256:%s %s@sha256:%s", m.Tag,
		bot.Blueprint, m.Files[bot.Blueprint].SHA256, bot.Buckets, m.Files[bot.Buckets].SHA256)
}

// stampedRevision is the source revision a build stamps in with
// -ldflags "-X github.com/open-bot-gaming-league/league/poker/engine/league.stampedRevision=<sha>",
// as the image's builds do: they build from a copy of the tree without
// .git, so the toolchain has no VCS stamp to give.
var stampedRevision string

// RunnerVersion is this binary's source revision: the one stamped in at
// build (stampedRevision), else the toolchain's VCS stamp (the commit, with
// "+dirty" when the tree had changes), else "devel" (go run, go test).
func RunnerVersion() string {
	if stampedRevision != "" {
		return stampedRevision
	}
	info, ok := debug.ReadBuildInfo()
	if !ok {
		return "devel"
	}
	var rev, dirty string
	for _, s := range info.Settings {
		switch s.Key {
		case "vcs.revision":
			rev = s.Value
		case "vcs.modified":
			if s.Value == "true" {
				dirty = "+dirty"
			}
		}
	}
	if rev == "" {
		return "devel"
	}
	return rev + dirty
}

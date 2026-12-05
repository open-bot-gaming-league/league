// Command ringtable serves a six-seat ring table to watch or to play at:
// bots from a pool play hand by hand, each hand when the page asks for it,
// so the page sets the pace, and a person may take chair 0. The page and
// its API are described in API.md.
//
//	ringtable -addr :8090 -bot Badger=guests/tgen@guests/tgen/animals/badger -bot Orca=pilot1.wasm@weights
//
// A -bot is Name=path, where path is a .wasm ring module or a Go bot package
// directory (built here); Name=path@dir also gives the bot the files in dir
// as its data.
package main

import (
	"embed"
	"flag"
	"fmt"
	"io/fs"
	"log"
	"net/http"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

//go:embed static
var static embed.FS

type botFlags []string

func (b *botFlags) String() string     { return strings.Join(*b, " ") }
func (b *botFlags) Set(v string) error { *b = append(*b, v); return nil }

func main() {
	addr := flag.String("addr", ":8090", "address to serve on")
	maxTables := flag.Int("tables", 16, "the most tables open at once, each holding six bots; the least recently used closes first")
	idle := flag.Duration("idle", 30*time.Minute, "a table not asked about for this long closes")
	hands := flag.Int("hands", 10000, "the most hands a table plays")
	var bots botFlags
	flag.Var(&bots, "bot", "a bot in the pool, Name=path or Name=path@datadir (repeat it)")
	flag.Parse()
	if len(bots) == 0 {
		log.Fatal("ringtable: no -bot: the pool is empty")
	}
	var pool []entrant
	start := time.Now()
	for _, b := range bots {
		t0 := time.Now()
		e, err := load(b)
		if err != nil {
			log.Fatal(err)
		}
		log.Printf("ringtable: loaded %s in %d ms (module %.12s)", e.Name, time.Since(t0).Milliseconds(), e.module)
		pool = append(pool, e)
	}
	s := newServer(pool, *hands, *maxTables, *idle)
	page, err := fs.Sub(static, "static")
	if err != nil {
		log.Fatal(err)
	}
	log.Printf("ringtable: %d bots in the pool, loaded in %d ms; serving on %s", len(pool), time.Since(start).Milliseconds(), *addr)
	log.Fatal(http.ListenAndServe(*addr, s.handler(page)))
}

// load reads a -bot flag (session.LoadModule).
func load(flagValue string) (entrant, error) {
	m, err := session.LoadModule(flagValue)
	if err != nil {
		return entrant{}, fmt.Errorf("ringtable: %w", err)
	}
	return entrant{Name: m.Name, module: m.Module, Seat: func() (sdk.Bot, error) { return m.Start() }}, nil
}

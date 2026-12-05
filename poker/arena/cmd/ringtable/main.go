// Command ringtable serves a six-seat ring table to watch or to play at:
// bots from a pool play hand by hand, each hand when the page asks for it,
// so the page sets the pace, and a person may take chair 0. The page and
// its API are described in API.md.
//
//	ringtable -addr :8090 -bot Badger=guests/tgen@guests/tgen/animals/badger -bot Pilot1=pilot1.wasm@weights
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
	"os"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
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
	for _, b := range bots {
		e, err := load(b)
		if err != nil {
			log.Fatal(err)
		}
		pool = append(pool, e)
	}
	s := newServer(pool, *hands, *maxTables, *idle)
	page, err := fs.Sub(static, "static")
	if err != nil {
		log.Fatal(err)
	}
	log.Printf("ringtable: %d bots in the pool, serving on %s", len(pool), *addr)
	log.Fatal(http.ListenAndServe(*addr, s.handler(page)))
}

// load reads a -bot flag: compiles the module (building a package
// directory first) and opens the data directory, if any.
func load(flagValue string) (entrant, error) {
	name, path, ok := strings.Cut(flagValue, "=")
	if !ok || name == "" || path == "" {
		return entrant{}, fmt.Errorf("ringtable: -bot %q is not Name=path", flagValue)
	}
	path, dataDir, _ := strings.Cut(path, "@")
	var wasm []byte
	var err error
	if strings.HasSuffix(path, ".wasm") {
		wasm, err = os.ReadFile(path)
	} else {
		wasm, err = session.Build(path)
	}
	if err != nil {
		return entrant{}, fmt.Errorf("ringtable: %s: %w", name, err)
	}
	p, err := arena.Compile(wasm)
	if err != nil {
		return entrant{}, fmt.Errorf("ringtable: %s: %w", name, err)
	}
	var data fs.FS
	if dataDir != "" {
		if _, err := os.Stat(dataDir); err != nil {
			return entrant{}, fmt.Errorf("ringtable: %s's data: %w", name, err)
		}
		data = os.DirFS(dataDir)
	}
	return entrant{Name: name, Seat: func() (sdk.Bot, error) { return session.Seat(p, data) }}, nil
}

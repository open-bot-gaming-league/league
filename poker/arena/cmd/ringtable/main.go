// Command ringtable serves a six-seat ring table to watch or to play at:
// bots from a pool play hand by hand, each hand when the page asks for it,
// so the page sets the pace, and a person may take chair 0. The page and
// its API are described in API.md.
//
//	ringtable -addr :8090 -bot Badger=guests/tgen@guests/tgen/animals/badger -bot Orca=pilot1.wasm@weights
//
// A -bot is Name=path, where path is a .wasm ring module or a Go bot package
// directory (built here); Name=path@dir also gives the bot the files in dir
// as its data. With -native DIR, a bot whose module has its artifact in
// DIR (DIR/<module sha>.native, session.LoadHouse) loads from that instead
// of compiling; DIR must be one the image owns. precompile makes them:
//
//	ringtable precompile ring/native ring/pilot1.wasm ring/tgen.wasm
//
// The image does it when it is built, and its entrypoint passes -native,
// so a new instance starts without compiling the house bots.
//
// As its own service (-snapshots, behind the one caller that keeps each
// table's snapshot), a chair may also hold a coach's version, whose files
// it brings down from the URLs that caller gives (kept in a folder of its
// own under -work while a seat holds the version), and
// -memory caps what the seats of every table hold in all (API.md, "Room").
// Those URLs are https; with -local-files (the local stack, never a
// service) they may also be http on this machine, where the web serves a
// version's files itself.
//
// With -record FILE it serves nothing: it plays -hands hands at one table
// only watched, opened with -seed, and writes them to FILE as the page
// reads them, for the page to play back with no server (record.go):
//
//	ringtable -record table.json -seed 7 -hands 40 -bot ...
package main

import (
	"embed"
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strconv"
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
	if len(os.Args) > 1 && os.Args[1] == "precompile" {
		if err := precompile(os.Args[2:]); err != nil {
			log.Fatal(err)
		}
		return
	}
	addr := flag.String("addr", ":8090", "address to serve on")
	maxTables := flag.Int("tables", 16, "the most tables open at once, each holding six bots; the least recently used closes first")
	idle := flag.Duration("idle", 30*time.Minute, "a table not asked about for this long closes")
	hands := flag.Int("hands", 10000, "the most hands a table plays")
	var bots botFlags
	flag.Var(&bots, "bot", "a bot in the pool, Name=path or Name=path@datadir (repeat it)")
	native := flag.String("native", "", "a directory the image owns with the pool's precompiled modules (ringtable precompile)")
	recordTo := flag.String("record", "", "write a recording of one watched table to this file (-seed, -hands) instead of serving")
	seed := flag.String("seed", "1", "with -record: the table's seed, a decimal string")
	snapshots := flag.Bool("snapshots", false, "answer each table's snapshot with every change, and take one back by api/restore (API.md): only behind a caller that keeps them from pages, as they hold the seed")
	memory := flag.Uint64("memory", 0, "the bytes of memory the seats of every table may hold in all: what would hold more is refused, busy (0: no limit; needs -snapshots)")
	var peaks botFlags
	flag.Var(&peaks, "peak", "with -memory, a pool bot's peak memory, Name=bytes (repeat it): its seats are limited to half again as much (a bot with none, to a seat's whole limit), and each table holds the largest of these spare, for a bot that replaces one that stopped")
	localFiles := flag.Bool("local-files", false, "with -snapshots, a version's files may come over http from this machine too: the local stack's web, which serves them itself; never in a service (K_SERVICE set)")
	ready := flag.Int("ready", defaultReady, "how many coaches' versions' compiled modules are kept once no seat holds them, ready to seat again: the least recently let go beyond it are dropped, and compiled again if seated again")
	work := flag.String("work", "", "the folder in which this process makes its own folder for the coaches' versions' files, kept while a seat holds them (default: the system's temporary one)")
	flag.Parse()
	if *ready < 0 {
		log.Fatalf("ringtable: -ready %d: how many to keep ready is 0 or more", *ready)
	}
	if *memory > 0 && !*snapshots {
		log.Fatal("ringtable: -memory refuses tables busy, for a caller that keeps them and opens them elsewhere: it needs -snapshots")
	}
	if err := checkLocalFiles(*localFiles, *snapshots, os.Getenv("K_SERVICE")); err != nil {
		log.Fatal(err)
	}
	reserves, err := reservesOf(peaks, *memory > 0)
	if err != nil {
		log.Fatal(err)
	}
	if len(bots) == 0 {
		log.Fatal("ringtable: no -bot: the pool is empty")
	}
	var pool []entrant
	start := time.Now()
	for _, b := range bots {
		t0 := time.Now()
		e, err := load(b, *native, reserves)
		if err != nil {
			log.Fatal(err)
		}
		how := "compiled"
		if e.precompiled {
			how = "precompiled"
		}
		log.Printf("ringtable: loaded %s in %d ms (module %.12s, %s)", e.Name, time.Since(t0).Milliseconds(), e.module, how)
		pool = append(pool, e)
	}
	for name := range reserves {
		if !slices.ContainsFunc(pool, func(e entrant) bool { return e.Name == name }) {
			log.Fatalf("ringtable: -peak %s: no such bot in the pool", name)
		}
	}
	s := newServer(pool, *hands, *maxTables, *idle)
	s.snapshots = *snapshots
	s.versions.Ready = *ready
	if *localFiles {
		src := newURLSource(maxFile)
		src.local = true
		s.versions.Source = src
	}
	if *memory > 0 {
		s.mem = &budget{limit: *memory}
	}
	page, err := fs.Sub(static, "static")
	if err != nil {
		log.Fatal(err)
	}
	if *recordTo != "" {
		n := 0
		f, err := os.Create(*recordTo)
		if err == nil {
			n, err = record(s, page, *seed, *hands, f)
			if cerr := f.Close(); err == nil {
				err = cerr
			}
		}
		if err != nil {
			log.Fatal(err)
		}
		log.Printf("ringtable: recorded %d hands at seed %s to %s", n, *seed, *recordTo)
		return
	}
	if s.versions.Work, err = workDir(*work); err != nil {
		log.Fatal(err)
	}
	l, err := net.Listen("tcp", *addr) // the address bound, said below: with port 0, the one the system picked
	if err != nil {
		log.Fatal(err)
	}
	log.Printf("ringtable: %d bots in the pool, loaded in %d ms; serving on %s", len(pool), time.Since(start).Milliseconds(), l.Addr())
	log.Fatal(http.Serve(l, s.handler(page)))
}

// load reads a -bot flag: session.LoadHouse with -native, else
// session.LoadModule. A bot with a reserve (-memory) is limited to it in
// each seat, and each of its seats holds it of -memory while it lives.
func load(flagValue, nativeDir string, reserves map[string]uint64) (entrant, error) {
	load := session.LoadModule
	if nativeDir != "" {
		load = func(spec string) (*session.Module, error) { return session.LoadHouse(spec, nativeDir) }
	}
	m, err := load(flagValue)
	if err != nil {
		return entrant{}, fmt.Errorf("ringtable: %w", err)
	}
	r, ok := reserves[m.Name]
	if !ok && reserves != nil {
		r = session.SeatMemory() // never measured: a seat's whole limit
	}
	return entrant{Name: m.Name, module: m.Module, precompiled: m.Precompiled, reserve: r,
		Seat: func() (sdk.Bot, error) { return m.StartWithin(r) }}, nil
}

// reservesOf is each pool bot's seat memory limit from its -peak flag
// (session.Reserve: half again its peak, as a defender's in a session),
// when the server's memory is limited (on); nil when it is not.
func reservesOf(peaks botFlags, on bool) (map[string]uint64, error) {
	if !on {
		if len(peaks) > 0 {
			return nil, fmt.Errorf("ringtable: -peak is for a server with -memory")
		}
		return nil, nil
	}
	out := map[string]uint64{}
	for _, p := range peaks {
		name, n, ok := strings.Cut(p, "=")
		bytes, err := strconv.ParseUint(n, 10, 64)
		if !ok || name == "" || err != nil || bytes == 0 {
			return nil, fmt.Errorf("ringtable: -peak %q is not Name=bytes", p)
		}
		out[name] = session.Reserve(bytes, 0) // with data, the seat is limited to less (session.SeatWithin): this bounds it
	}
	return out, nil
}

// precompile writes each .wasm module's native artifact into dir, as
// session.LoadHouse looks for it.
func precompile(args []string) error {
	if len(args) < 2 {
		return fmt.Errorf("ringtable precompile: want DIR FILE.wasm...")
	}
	dir, paths := args[0], args[1:]
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	for _, p := range paths {
		if !strings.HasSuffix(p, ".wasm") {
			return fmt.Errorf("ringtable precompile: %s is not a .wasm file", p)
		}
		wasm, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		t0 := time.Now()
		native, err := arena.Precompile(wasm)
		if err != nil {
			return fmt.Errorf("ringtable precompile: %s: %w", p, err)
		}
		out := filepath.Join(dir, session.NativeName(wasm))
		if err := os.WriteFile(out, native, 0o644); err != nil {
			return err
		}
		log.Printf("ringtable: precompiled %s as %s in %d ms (%d bytes)", p, out, time.Since(t0).Milliseconds(), len(native))
	}
	return nil
}

// checkLocalFiles refuses -local-files where it does not belong: without
// -snapshots (no version sits without it), or in a Cloud Run service
// (kService, $K_SERVICE, set), where http on this machine could be
// anything in the container but the league's storage.
func checkLocalFiles(on, snapshots bool, kService string) error {
	switch {
	case !on:
		return nil
	case kService != "":
		return fmt.Errorf("ringtable: -local-files is for the local stack, and this is the service %q: a version's files come over https", kService)
	case !snapshots:
		return errors.New("ringtable: -local-files brings versions' files, and only -snapshots seats a version")
	}
	return nil
}

// workDir makes the folder this process keeps versions' files in, a new
// one inside parent ("": the system's temporary folder): the server
// deletes a version's files when its own seats are done with them, so no
// other process may share the folder, as two given the same -work would.
// The folder outlives the process: on Cloud Run the instance's files,
// kept in its memory, go with the instance; elsewhere it is left for
// whoever cleans -work.
func workDir(parent string) (string, error) {
	return os.MkdirTemp(parent, "ringtable-")
}

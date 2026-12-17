package session

import (
	"errors"
	"fmt"
	"io/fs"
	"log"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// Module is a bot compiled once, to seat as often as a session or a ring
// table needs it: its name, its shas, and its data. Precompiled says its
// program came from its native artifact (see LoadHouse) rather than a compile.
type Module struct {
	Entrant
	Precompiled bool
	prog        *arena.Program
	data        fs.FS
	// program is the program as got from the cache, held until let go
	// (Fetcher.LetGo).
	program cached
}

// compiled is every module compiled in this process, by its sha: bots
// that share a module (the animals share tgen's, each with its own data)
// compile it once. A Program starts any number of bots, concurrently.
var compiled = newProgramCache(arena.LoadNative)

// programCache compiles each module once. Different modules compile at
// the same time (a table that seats several versions loads them in
// parallel); a second ask for a module being compiled waits for that
// compile, and gets what it gave. Each ask that got a program holds it
// until it lets go (letGo); one no ask holds any longer is kept ready,
// compiled, among the last ones let go. One that is never let go (the
// house's, and any a process loads to keep) is held for good.
type programCache struct {
	mu   sync.Mutex
	load func(wasm, native []byte) (p *arena.Program, stale, err error)
	by   map[string]*compiling
	// ready is the programs no ask holds, kept, the least recently let go
	// first.
	ready []*compiling
}

// compiling is a module's compile, kept by key: done closes when it has
// finished. holds counts the asks that got its program and have not let
// go of it.
type compiling struct {
	key   string
	done  chan struct{}
	got   cached
	err   error
	holds int
}

// cached is a program an ask got, and the compile it holds (letGo).
type cached struct {
	prog        *arena.Program
	precompiled bool
	held        *compiling
}

func newProgramCache(load func(wasm, native []byte) (*arena.Program, error, error)) *programCache {
	return &programCache{load: load, by: map[string]*compiling{}}
}

// get is the module with sha, loaded from wasm (and native, its artifact
// from the directory from, if it has one) if it is the first; a module
// that fails to compile is not kept, so it fails again (an ask that waited
// on that compile gets its error). An artifact that cannot be used is
// logged, with why, and the module is compiled instead. A module is kept
// apart by where its artifact came from: one loaded from its wasm alone
// (Load) never gets a program an artifact made, and one loaded from the
// image's artifacts never gets one from the league's artifact of a coach's
// module, nor the other way, whatever loaded the same sha first. The
// program got is held until let go (letGo); one kept ready is held again.
func (c *programCache) get(name, sha string, wasm, native []byte, from string) (cached, error) {
	key := sha
	if native != nil {
		key += " native " + from
	}
	c.mu.Lock()
	if e, ok := c.by[key]; ok {
		e.holds++
		c.ready = slices.DeleteFunc(c.ready, func(r *compiling) bool { return r == e })
		c.mu.Unlock()
		<-e.done
		if e.err != nil {
			return cached{}, e.err // a failed compile is not kept: nothing to hold
		}
		return e.got, nil
	}
	e := &compiling{key: key, done: make(chan struct{}), holds: 1}
	c.by[key] = e
	c.mu.Unlock()
	defer close(e.done)
	p, stale, err := c.load(wasm, native)
	if stale != nil {
		log.Printf("session: %s: its native artifact was not used, so it was compiled: %v", name, stale)
	}
	if err != nil {
		c.mu.Lock()
		delete(c.by, key)
		c.mu.Unlock()
		e.err = err
		return cached{}, err
	}
	e.got = cached{prog: p, precompiled: native != nil && stale == nil, held: e}
	return e.got, nil
}

// letGo is an ask done with the program it got (got.held): a bot started
// from it no longer runs. Once no ask holds it, it is kept ready; the
// least recently let go beyond the last keep are
// dropped, compiled again if asked for again. It returns the keys
// dropped.
func (c *programCache) letGo(got cached, keep int) (dropped []string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if e := got.held; e != nil {
		if e.holds--; e.holds == 0 && c.by[e.key] == e {
			c.ready = append(c.ready, e)
		}
	}
	for len(c.ready) > max(keep, 0) {
		r := c.ready[0]
		c.ready = c.ready[1:]
		delete(c.by, r.key)
		dropped = append(dropped, r.key)
	}
	return dropped
}

// LoadModule reads a bot given as Name=path or Name=path@datadir: path is
// a ring module's .wasm file or a Go bot's package directory (built here
// as a ring module); datadir, if given, is the bot's data. It compiles the
// module (see LoadHouse for the house bots' precompiled ones).
func LoadModule(spec string) (*Module, error) {
	return loadSpec(spec, "")
}

// LoadHouse is LoadModule for the house bots, whose modules the image
// compiled when it was built (ringtable precompile): a module with its
// artifact in nativeDir, as nativeDir/<module sha>.native, loads from that
// instead of compiling. Loading an artifact runs its machine code as it
// is, so nativeDir must be a directory the image owns, never one a coach's
// files can reach. An artifact that cannot be used is logged, and the
// module compiled.
func LoadHouse(spec, nativeDir string) (*Module, error) {
	if nativeDir == "" {
		return nil, fmt.Errorf("session: LoadHouse with no directory of artifacts")
	}
	return loadSpec(spec, nativeDir)
}

// LoadTrusted is LoadHouse's bot given in parts, as Load takes them: a
// module whose sha has an artifact in nativeDir loads from it, any other
// is compiled. nativeDir must hold only artifacts the league compiled
// itself: the image's, or one a session job downloaded from where the
// league keeps the artifact it made of a coach's module when it checked
// it. Never a file a coach's upload can reach.
func LoadTrusted(name, path, dataDir, nativeDir string) (*Module, error) {
	if nativeDir == "" {
		return nil, fmt.Errorf("session: LoadTrusted with no directory of artifacts")
	}
	return load(name, path, dataDir, nativeDir)
}

func loadSpec(spec, nativeDir string) (*Module, error) {
	name, path, ok := strings.Cut(spec, "=")
	if !ok || name == "" || path == "" {
		return nil, fmt.Errorf("session: %q is not Name=path or Name=path@datadir", spec)
	}
	path, dataDir, _ := strings.Cut(path, "@")
	return load(name, path, dataDir, nativeDir)
}

// Load is LoadModule's bot given in parts: its name, the path of its
// module (a .wasm file, or a Go bot's package directory), and its data
// directory, if it has one ("" if not). It compiles the module: a file
// beside it is never read as its machine code.
func Load(name, path, dataDir string) (*Module, error) {
	return load(name, path, dataDir, "")
}

func load(name, path, dataDir, nativeDir string) (*Module, error) {
	var wasm []byte
	var err error
	if strings.HasSuffix(path, ".wasm") {
		wasm, err = os.ReadFile(path)
	} else {
		wasm, err = Build(path)
	}
	if err != nil {
		return nil, fmt.Errorf("session: %s: %w", name, err)
	}
	var files arena.Files
	data := ""
	if dataDir != "" {
		files, err = dataFiles(dataDir)
		if err == nil {
			data, err = DataSHA(files)
		}
		if err != nil {
			return nil, fmt.Errorf("session: %s's data: %w", name, err)
		}
	}
	return build(name, wasm, files, data, nativeDir)
}

// build is the module of wasm, with the data files whose sha is data (none:
// ""), compiled once in this process (or loaded from its artifact in
// nativeDir, if it has one there). The module holds its program until it
// is let go of (Fetcher.LetGo): one never let go is held for good.
func build(name string, wasm []byte, files arena.Files, data, nativeDir string) (*Module, error) {
	m := &Module{Entrant: Entrant{Name: name, Module: ModuleSHA(wasm), Data: data}}
	var native []byte
	if nativeDir != "" {
		var err error
		if native, err = readNative(filepath.Join(nativeDir, m.Module+".native")); err != nil {
			return nil, fmt.Errorf("session: %s: %w", name, err)
		}
	}
	c, err := compiled.get(name, m.Module, wasm, native, nativeDir)
	if err != nil {
		return nil, fmt.Errorf("session: %s: %w", name, err)
	}
	m.prog, m.Precompiled, m.program = c.prog, c.precompiled, c
	if data != "" {
		m.data = files
	}
	return m, nil
}

// NativeName is the file a module's artifact has in a directory of them:
// its module sha (ModuleSHA) and ".native".
func NativeName(wasm []byte) string { return ModuleSHA(wasm) + ".native" }

// readNative is an artifact file's bytes; no file is no artifact (nil),
// not an error.
func readNative(path string) ([]byte, error) {
	b, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	return b, err
}

// dataFiles lists a data directory's files once, as the mount a seat is
// given, so the bot reads exactly the files DataSHA hashes and no others.
// The directory may be a link. A link to a file inside it is followed, as reading it would; a link to a folder,
// or anything else that isn't a file or a folder, is an error. The files
// must not change while the module is in use: they are read when read.
func dataFiles(dir string) (arena.Files, error) {
	dir, err := filepath.EvalSymlinks(dir) // the directory itself may be a link
	if err != nil {
		return nil, err
	}
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		return nil, fmt.Errorf("%s is not a directory", dir)
	}
	files := arena.Files{}
	err = filepath.WalkDir(dir, func(host string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		rel, err := filepath.Rel(dir, host)
		if err != nil {
			return err
		}
		if d.Type()&fs.ModeSymlink != 0 {
			info, err := os.Stat(host)
			if err != nil {
				return err
			}
			if !info.Mode().IsRegular() {
				return fmt.Errorf("%s links to something that isn't a file", rel)
			}
		} else if !d.Type().IsRegular() {
			return fmt.Errorf("%s is neither a file nor a folder", rel)
		}
		files[filepath.ToSlash(rel)] = host
		return nil
	})
	return files, err
}

// Start loads the bot for a ring seat (Seat).
func (m *Module) Start() (*arena.Bot, error) { return Seat(m.prog, m.data) }

// StartWithin loads the bot for a ring seat with its memory limited to
// memory bytes (SeatWithin; 0: Limits' own).
func (m *Module) StartWithin(memory uint64) (*arena.Bot, error) {
	return SeatWithin(m.prog, m.data, memory)
}

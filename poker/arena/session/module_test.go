package session

import (
	"bytes"
	"context"
	"io/fs"
	"log"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// LoadModule names a bot, its module's sha and its data's; a bad spec, a
// missing module or data directory is an error.
func TestLoadModule(t *testing.T) {
	m, err := LoadModule("Badger=../guests/tgen@../guests/tgen/animals/badger")
	if err != nil {
		t.Fatal(err)
	}
	data, _ := DataSHA(os.DirFS("../guests/tgen/animals/badger"))
	if hex := regexp.MustCompile("^[0-9a-f]{64}$"); m.Name != "Badger" || !hex.MatchString(m.Module) || m.Data != data {
		t.Fatalf("%+v", m.Entrant)
	}
	b, err := m.Start()
	if err != nil || b.Fault() != nil {
		t.Fatalf("%v %v", err, b.Fault())
	}
	b.Close()
	for _, spec := range []string{"Badger", "=../guests/tgen", "Badger=", "Badger=../guests/nothing", "Badger=nothing.wasm",
		"Badger=../guests/tgen@../guests/tgen/animals/nothing"} {
		if _, err := LoadModule(spec); err == nil {
			t.Errorf("%s: loaded", spec)
		}
	}
}

// A bot's data is listed once, and the seat's mount is that list: a link
// to a file is followed both when hashing and when reading, so changing
// what it points at changes the sha; a link to a folder, or a dangling
// one, is refused; the data directory itself may be a link.
func TestDataFiles(t *testing.T) {
	out, dir := t.TempDir(), t.TempDir()
	target := filepath.Join(out, "t.bin")
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.WriteFile(target, []byte("a"), 0o644))
	must(os.WriteFile(filepath.Join(dir, "real.bin"), []byte("r"), 0o644))
	must(os.Mkdir(filepath.Join(dir, "sub"), 0o755))
	must(os.Symlink(target, filepath.Join(dir, "sub", "link.bin")))
	sha := func(d string) string {
		t.Helper()
		f, err := dataFiles(d)
		must(err)
		if len(f) != 2 || f["real.bin"] == "" || f["sub/link.bin"] == "" {
			t.Fatalf("files %v", f)
		}
		b, err := fs.ReadFile(f, "sub/link.bin")
		must(err)
		s, err := DataSHA(f)
		must(err)
		return string(b) + " " + s
	}
	before := sha(dir)
	root := filepath.Join(out, "root")
	must(os.Symlink(dir, root))
	if sha(root) != before {
		t.Fatal("the same data through a linked directory, another sha")
	}
	must(os.WriteFile(target, []byte("b"), 0o644))
	if after := sha(dir); after == before || after[0] != 'b' {
		t.Fatalf("a linked file changed: %s then %s", before, after)
	}
	for name, link := range map[string]string{"folder": out, "dangling": filepath.Join(out, "none")} {
		bad := t.TempDir()
		must(os.Symlink(link, filepath.Join(bad, "l")))
		if _, err := dataFiles(bad); err == nil {
			t.Errorf("a link to a %s was taken", name)
		}
	}
}

// A session of real bots: the planned modules sit down, play to the cap,
// and their records carry their sandboxes' reports and names.
func TestRunOnWasmBots(t *testing.T) {
	var pool []Entrant
	mods := map[string]*Module{}
	for i, spec := range []string{"Mine=../guests/tgen@../guests/tgen/animals/jaguar",
		"Badger=../guests/tgen@../guests/tgen/animals/badger", "Cheetah=../guests/tgen@../guests/tgen/animals/cheetah"} {
		m, err := LoadModule(spec)
		if err != nil {
			t.Fatal(err)
		}
		mods[m.Name] = m
		if i > 0 {
			pool = append(pool, m.Entrant)
		}
	}
	p, err := NewPlan("w", 3, 2, mods["Mine"].Entrant, pool)
	if err != nil {
		t.Fatal(err)
	}
	p.HandCap = 20
	s := newCalls(t)
	seat := func(_ int, e Entrant) (sdk.Bot, error) { return mods[e.Name].Start() }
	recs, err := Run(context.Background(), p, Options{Seat: seat, Sink: s})
	if err != nil {
		t.Fatal(err)
	}
	withData := 0
	for i, r := range recs {
		if r.Stop != "cap" || r.Hands != 20 || len(r.Entries) != 6 || len(s.lines[i]) != 20 {
			t.Fatalf("table %d: %s after %d hands, %d entries", i, r.Stop, r.Hands, len(r.Entries))
		}
		for c, e := range r.Entries {
			want := p.Challenger
			if x := p.Table[i].Seats[c]; x >= 0 {
				want = p.Pool[x]
			}
			if e.Name != want.Name || e.Module != want.Module || e.Data != want.Data || e.Decisions == 0 || e.Fuel == 0 || e.Fault != "" ||
				!strings.HasPrefix(s.lines[i][0].Seats[c].Name, want.Name) {
				t.Fatalf("table %d chair %d: %+v, planned %s", i, c, e, want.Name)
			}
			if e.Data != "" {
				withData++
			}
		}
	}
	if withData == 0 {
		t.Fatal("no entry had data: the data sha went unchecked")
	}
}

// Bots that share a module compile it once: the animals are one module
// with four data directories. Each still reads its own data.
func TestLoadModuleCompilesEachModuleOnce(t *testing.T) {
	wasm, err := Build("../guests/tgen")
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "tgen.wasm")
	if err := os.WriteFile(path, wasm, 0o644); err != nil {
		t.Fatal(err)
	}
	n := 0
	old := compiled
	compiled = newProgramCache(func(w, native []byte) (*arena.Program, error, error) { n++; return arena.LoadNative(w, native) })
	defer func() { compiled = old }()
	var ms []*Module
	for _, animal := range []string{"badger", "jaguar"} {
		m, err := LoadModule("A=" + path + "@../guests/tgen/animals/" + animal)
		if err != nil {
			t.Fatal(err)
		}
		ms = append(ms, m)
	}
	if n != 1 || ms[0].prog != ms[1].prog || ms[0].Data == ms[1].Data {
		t.Fatalf("%d compiles for one module twice; one program %v; data %s %s", n, ms[0].prog == ms[1].prog, ms[0].Data, ms[1].Data)
	}
	for _, m := range ms {
		b, err := m.Start()
		if err != nil || b.Fault() != nil {
			t.Fatalf("%v %v", err, b.Fault())
		}
		b.Close()
	}
	// A module that does not compile is not kept: it fails each time.
	bad := filepath.Join(t.TempDir(), "bad.wasm")
	if err := os.WriteFile(bad, []byte("not wasm"), 0o644); err != nil {
		t.Fatal(err)
	}
	for range 2 {
		if _, err := LoadModule("B=" + bad); err == nil {
			t.Fatal("a module that does not compile loaded")
		}
	}
	if n != 3 {
		t.Fatalf("%d compiles: the bad module should be tried each time", n)
	}
}

// LoadHouse loads a module from its artifact in the directory it is given;
// one whose artifact cannot be used is compiled, and the log says why; with
// no artifact it is compiled and nothing is logged. LoadModule and Load
// never read an artifact: not one beside the .wasm, not one in any
// directory.
func TestLoadHouseUsesItsArtifacts(t *testing.T) {
	wasm, err := Build("../guests/tgen")
	if err != nil {
		t.Fatal(err)
	}
	native, err := arena.Precompile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	var logged strings.Builder
	log.SetOutput(&logged)
	defer log.SetOutput(os.Stderr)
	old := compiled
	defer func() { compiled = old }()
	changed := append(bytes.Clone(native[:len(native)-1]), native[len(native)-1]^1)
	for _, c := range []struct {
		name        string
		inDir       []byte // the artifact in the house directory (nil: none)
		beside      []byte // a file beside the .wasm, path.native (nil: none)
		house       bool   // LoadHouse; else LoadModule
		precompiled bool
		log         string
	}{
		{"its artifact", native, nil, true, true, ""},
		{"no artifact", nil, nil, true, false, ""},
		{"a changed artifact", changed, nil, true, false, "A: its native artifact was not used, so it was compiled: its machine code's sha256"},
		{"another module's artifact", []byte("obgl-native 1\nmodule 00\n\nx"), nil, true, false, "A: its native artifact was not used, so it was compiled: its header"},
		{"LoadHouse ignores a file beside the wasm", nil, native, true, false, ""},
		{"LoadModule ignores a file beside the wasm", nil, native, false, false, ""},
	} {
		t.Run(c.name, func(t *testing.T) {
			compiled = newProgramCache(arena.LoadNative)
			logged.Reset()
			path := filepath.Join(t.TempDir(), "tgen.wasm")
			dir := t.TempDir()
			if err := os.WriteFile(path, wasm, 0o644); err != nil {
				t.Fatal(err)
			}
			if c.inDir != nil {
				if err := os.WriteFile(filepath.Join(dir, NativeName(wasm)), c.inDir, 0o644); err != nil {
					t.Fatal(err)
				}
			}
			if c.beside != nil {
				if err := os.WriteFile(path+".native", c.beside, 0o644); err != nil {
					t.Fatal(err)
				}
			}
			spec := "A=" + path + "@../guests/tgen/animals/badger"
			var m *Module
			if c.house {
				m, err = LoadHouse(spec, dir)
			} else {
				m, err = LoadModule(spec)
			}
			if err != nil {
				t.Fatal(err)
			}
			if m.Precompiled != c.precompiled {
				t.Fatalf("precompiled %v", m.Precompiled)
			}
			if got := logged.String(); c.log == "" && got != "" || !strings.Contains(got, c.log) {
				t.Fatalf("logged %q, want %q", got, c.log)
			}
			b, err := m.Start()
			if err != nil || b.Fault() != nil {
				t.Fatalf("%v %v", err, b.Fault())
			}
			b.Close()
		})
	}
	if _, err := LoadHouse("A=x.wasm", ""); err == nil {
		t.Fatal("LoadHouse with no directory")
	}
}

// A module loaded from its artifact and the same module loaded from its
// wasm alone are kept apart in the process: Load (a coach's module) never
// gets a program an artifact made, in either order, and LoadHouse still
// gets its artifact's after a Load of the same bytes.
func TestLoadNeverReusesAnArtifactsProgram(t *testing.T) {
	built, err := Build("../guests/tgen")
	if err != nil {
		t.Fatal(err)
	}
	old := compiled
	defer func() { compiled = old }()
	for _, houseFirst := range []bool{true, false} {
		compiled = newProgramCache(arena.LoadNative)
		dir, path := t.TempDir(), filepath.Join(t.TempDir(), "m.wasm")
		if err := os.WriteFile(path, built, 0o644); err != nil {
			t.Fatal(err)
		}
		art, err := arena.Precompile(built)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, NativeName(built)), art, 0o644); err != nil {
			t.Fatal(err)
		}
		house := func() bool {
			m, err := LoadTrusted("H", path, "", dir)
			if err != nil {
				t.Fatal(err)
			}
			return m.Precompiled
		}
		coach := func() bool {
			m, err := Load("C", path, "")
			if err != nil {
				t.Fatal(err)
			}
			return m.Precompiled
		}
		var h, c bool
		if houseFirst {
			h, c = house(), coach()
		} else {
			c, h = coach(), house()
		}
		if !h || c {
			t.Fatalf("house first %v: house precompiled %v, coach precompiled %v", houseFirst, h, c)
		}
	}
}

// The image's artifacts and the league's artifact of a coach's module are
// two sources: a module loaded from one never gets the program the other
// made, in either order, even when the other's artifact is unusable (the
// coach's is then compiled, not served from the image's load).
func TestLoadTrustedKeepsEachArtifactDirApart(t *testing.T) {
	built, err := Build("../guests/tgen")
	if err != nil {
		t.Fatal(err)
	}
	old := compiled
	defer func() { compiled = old }()
	for _, imageFirst := range []bool{true, false} {
		compiled = newProgramCache(arena.LoadNative)
		path := filepath.Join(t.TempDir(), "m.wasm")
		if err := os.WriteFile(path, built, 0o644); err != nil {
			t.Fatal(err)
		}
		image, league := t.TempDir(), t.TempDir()
		art, err := arena.Precompile(built)
		if err != nil {
			t.Fatal(err)
		}
		os.WriteFile(filepath.Join(image, NativeName(built)), art, 0o644)
		os.WriteFile(filepath.Join(league, NativeName(built)), []byte("not an artifact"), 0o644)
		load := func(name, dir string) *Module {
			m, err := LoadTrusted(name, path, "", dir)
			if err != nil {
				t.Fatal(err)
			}
			return m
		}
		var h, c *Module
		if imageFirst {
			h, c = load("House", image), load("Coach", league)
		} else {
			c, h = load("Coach", league), load("House", image)
		}
		if !h.Precompiled || c.Precompiled || h.prog == c.prog {
			t.Fatalf("image first %v: house precompiled %v, coach precompiled %v, same program %v",
				imageFirst, h.Precompiled, c.Precompiled, h.prog == c.prog)
		}
	}
}

// Different modules compile at the same time, and a module asked for
// twice at once compiles once: both asks get its program.
func TestProgramCacheCompilesModulesInParallel(t *testing.T) {
	entered := make(chan string, 4)
	release := make(chan struct{})
	var mu sync.Mutex
	n := map[string]int{}
	c := newProgramCache(func(w, _ []byte) (*arena.Program, error, error) {
		mu.Lock()
		n[string(w)]++
		mu.Unlock()
		entered <- string(w)
		<-release
		return &arena.Program{}, nil, nil
	})
	got := make(chan cached, 3)
	for _, w := range []string{"a", "b", "a"} {
		go func() {
			p, err := c.get("bot", w, []byte(w), nil, "")
			if err != nil {
				t.Error(err)
			}
			got <- p
		}()
	}
	deadline := time.After(10 * time.Second)
	for range 2 { // a and b compile at once: neither waits for the other
		select {
		case <-entered:
		case <-deadline:
			t.Fatal("two different modules did not compile at the same time")
		}
	}
	close(release)
	var ps []cached
	for range 3 {
		select {
		case p := <-got:
			ps = append(ps, p)
		case <-deadline:
			t.Fatal("an ask never got its program")
		}
	}
	mu.Lock()
	defer mu.Unlock()
	if n["a"] != 1 || n["b"] != 1 {
		t.Fatalf("compiles %v, want each module once", n)
	}
}

// A program let go of is kept ready among the last ones let go: past
// that, the least recently let go is dropped and compiled again if asked
// for again. One is let go of only when every ask that got it has let go;
// one asked for again is held until let go again. One still held (as the
// house's always are) is never dropped.
func TestProgramsLetGoAreKeptReady(t *testing.T) {
	loads := map[string]int{}
	c := newProgramCache(func(w, _ []byte) (*arena.Program, error, error) {
		loads[string(w)]++
		return &arena.Program{}, nil, nil
	})
	get := func(k string) cached {
		t.Helper()
		p, err := c.get("bot", k, []byte(k), nil, "")
		if err != nil {
			t.Fatal(err)
		}
		return p
	}
	letGo := func(keep int, want []string, gots ...cached) {
		t.Helper()
		var dropped []string
		for _, g := range gots {
			dropped = append(dropped, c.letGo(g, keep)...)
		}
		if !slices.Equal(dropped, want) {
			t.Fatalf("keeping %d: dropped %v, want %v", keep, dropped, want)
		}
	}
	house := get("house") // never let go
	seated := get("seated")
	v1, v2, v3 := get("v1"), get("v2"), get("v3")
	v3b := get("v3")                    // a second seat of v3
	letGo(2, nil, v1, v2, v3, cached{}) // v3 is still held
	letGo(2, []string{"v1"}, v3b)       // v3's last seat: v1, v2, v3 kept ready, two kept
	v2b := get("v2")                    // seated again
	v4 := get("v4")
	letGo(1, []string{"v3"}, v4) // v2, held again, is not one of those kept ready
	letGo(2, nil, v2b)
	letGo(0, []string{"v4", "v2"}, cached{})
	if get("house").prog != house.prog || get("seated").prog != seated.prog {
		t.Fatal("a program still held was compiled again")
	}
	get("v1")
	get("v3")
	want := map[string]int{"house": 1, "seated": 1, "v1": 2, "v2": 1, "v3": 2, "v4": 1}
	if !maps.Equal(loads, want) {
		t.Fatalf("compiled %v, want %v", loads, want)
	}
}

package session

import (
	"context"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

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
	compiled = &programCache{compile: func(w []byte) (*arena.Program, error) { n++; return arena.Compile(w) }, by: map[string]*arena.Program{}}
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

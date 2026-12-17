package session

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// mapSource serves files from a map, counting what each place gave.
type mapSource struct {
	mu  sync.Mutex
	at  map[string][]byte
	got map[string]int
}

func (m *mapSource) Fetch(_ context.Context, from, path string) error {
	m.mu.Lock()
	b, ok := m.at[from]
	m.got[from]++
	m.mu.Unlock()
	if !ok {
		return errors.New("no such object")
	}
	return os.WriteFile(path, b, 0o644)
}

func fetcherFor(t *testing.T, src Source) Fetcher {
	return Fetcher{Source: src, Work: t.TempDir(), Now: time.Now, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
}

// Fetch brings each module and data down once, wherever several bots use
// them; refuses a module or data that is not its sha before anything is
// compiled, and keeps neither; refuses a sha that is not one; and loads
// the other bots when one does not.
func TestFetchChecksEachShaBeforeAnyCompile(t *testing.T) {
	wasm, err := Build("../guests/tgen")
	if err != nil {
		t.Fatal(err)
	}
	other := append(append([]byte(nil), wasm...), 0, 2, 1, 'x') // a module of another sha
	badger, err := dataFiles("../guests/tgen/animals/badger")
	if err != nil {
		t.Fatal(err)
	}
	data, _ := DataSHA(badger)
	src := &mapSource{at: map[string][]byte{"m": wasm, "other": other}, got: map[string]int{}}
	dataAt := map[string]string{}
	for p, host := range badger {
		b, _ := os.ReadFile(host)
		src.at["d/"+p], dataAt[p] = b, "d/"+p
		src.at["bad/"+p] = append(b, '!')
	}
	badAt := map[string]string{}
	for p := range dataAt {
		badAt[p] = "bad/" + p
	}
	n := 0
	old := compiled
	compiled = newProgramCache(func(w, native []byte) (*arena.Program, error, error) {
		n++
		return arena.LoadNative(w, native)
	})
	defer func() { compiled = old }()
	mod := ModuleSHA(wasm)
	wants := []Want{
		{Entrant: Entrant{Name: "A", Module: mod, Data: data}, From: Where{Module: "m", Data: dataAt}},
		{Entrant: Entrant{Name: "B", Module: mod, Data: data}, From: Where{Module: "m", Data: dataAt}},
		{Entrant: Entrant{Name: "Not its sha", Module: other63(mod)}, From: Where{Module: "other"}},
		{Entrant: Entrant{Name: "Bad data", Module: mod, Data: other63(data)}, From: Where{Module: "m", Data: badAt}},
		{Entrant: Entrant{Name: "Not a sha", Module: "../../escape"}, From: Where{Module: "m"}},
	}
	f := fetcherFor(t, src)
	got := f.Fetch(context.Background(), wants)
	for i, w := range []string{"", "", "came down as module", "came down as data", "not a module sha"} {
		switch {
		case w == "" && (got[i].Err != nil || got[i].Module == nil || got[i].Module.Data != data):
			t.Fatalf("%s: %v", wants[i].Name, got[i].Err)
		case w != "" && (got[i].Err == nil || !strings.Contains(got[i].Err.Error(), w)):
			t.Fatalf("%s: %v, want %q", wants[i].Name, got[i].Err, w)
		}
	}
	if n != 1 {
		t.Fatalf("%d compiles: want the one good module's", n)
	}
	if src.got["m"] != 1 || src.got["other"] != 1 {
		t.Fatalf("fetches %v: each module once", src.got)
	}
	for p := range dataAt {
		if src.got["d/"+p] != 1 {
			t.Fatalf("%s came down %d times", p, src.got["d/"+p])
		}
	}
	kept, _ := filepath.Glob(filepath.Join(f.Work, "*", "*"))
	for _, k := range kept {
		if b := filepath.Base(k); b != mod+".wasm" && b != data {
			t.Fatalf("kept %s", k)
		}
	}
	// A second fetch finds the files kept: nothing comes down again.
	again := f.Fetch(context.Background(), wants[:1])
	if again[0].Err != nil || src.got["m"] != 1 {
		t.Fatalf("%v, module fetched %d times", again[0].Err, src.got["m"])
	}
}

// Release deletes a module's and a data's files and the league's artifact
// of the module: Work holds what it held before the fetch, and a fetch
// after it brings them down again. The module's programs, compiled and
// loaded from its artifact, stay: none is compiled again. A sha that is
// not one deletes nothing.
func TestReleaseDeletesTheFiles(t *testing.T) {
	wasm, err := Build("../guests/tgen")
	if err != nil {
		t.Fatal(err)
	}
	native, err := arena.Precompile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	badger, err := dataFiles("../guests/tgen/animals/badger")
	if err != nil {
		t.Fatal(err)
	}
	data, _ := DataSHA(badger)
	src := &mapSource{at: map[string][]byte{"m": wasm, "n": native}, got: map[string]int{}}
	dataAt := map[string]string{}
	for p, host := range badger {
		b, _ := os.ReadFile(host)
		src.at["d/"+p], dataAt[p] = b, "d/"+p
	}
	loads := 0
	old := compiled
	compiled = newProgramCache(func(w, native []byte) (*arena.Program, error, error) {
		loads++
		return arena.LoadNative(w, native)
	})
	defer func() { compiled = old }()
	mod := ModuleSHA(wasm)
	f := fetcherFor(t, src)
	kept := func() []string {
		var got []string
		for _, sub := range []string{"modules", "native", "data"} {
			es, _ := os.ReadDir(filepath.Join(f.Work, sub))
			for _, e := range es {
				got = append(got, sub+"/"+e.Name())
			}
		}
		return got
	}
	for round := 1; round <= 3; round++ {
		for _, w := range []Want{
			{Entrant: Entrant{Name: "Compiled", Module: mod, Data: data}, From: Where{Module: "m", Data: dataAt}},
			{Entrant: Entrant{Name: "From its artifact", Module: mod, Data: data}, From: Where{Module: "m", Data: dataAt, Native: "n"}},
		} {
			got := f.Fetch(context.Background(), []Want{w})
			if got[0].Err != nil {
				t.Fatalf("round %d, %s: %v", round, w.Name, got[0].Err)
			}
			if w.From.Native != "" && !got[0].Precompiled {
				t.Fatalf("round %d: not loaded from its artifact", round)
			}
		}
		if len(kept()) != 3 {
			t.Fatalf("round %d: kept %v: want its module, artifact and data", round, kept())
		}
		if err := f.Release("../native/"+mod, "../modules"); err != nil || len(kept()) != 3 {
			t.Fatalf("not shas deleted something: %v, kept %v", err, kept())
		}
		if err := f.Release(mod, data); err != nil {
			t.Fatal(err)
		}
		if len(kept()) != 0 {
			t.Fatalf("round %d, released: kept %v", round, kept())
		}
		if loads != 2 {
			t.Fatalf("round %d: %d programs made, want the module's two, once each", round, loads)
		}
		if src.got["m"] != round || src.got["n"] != round {
			t.Fatalf("round %d: module came down %d times, artifact %d", round, src.got["m"], src.got["n"])
		}
	}
}

// LetGo lets go of the program a loaded bot holds, by how it was loaded:
// a module's compiled program and the one from its artifact are held
// apart. One that no bot holds is kept ready (Ready); with none kept
// ready it is dropped at once, while the other, still held, is not. A
// house bot of the same module (Load) holds its program for good.
func TestLetGoHoldsEachProgramApart(t *testing.T) {
	wasm, err := Build("../guests/tgen")
	if err != nil {
		t.Fatal(err)
	}
	native, err := arena.Precompile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	src := &mapSource{at: map[string][]byte{"m": wasm, "n": native}, got: map[string]int{}}
	loads := map[bool]int{} // by whether from the artifact
	old := compiled
	compiled = newProgramCache(func(w, native []byte) (*arena.Program, error, error) {
		loads[native != nil]++
		return arena.LoadNative(w, native)
	})
	defer func() { compiled = old }()
	mod := ModuleSHA(wasm)
	f := fetcherFor(t, src)
	raw := Want{Entrant: Entrant{Name: "Compiled", Module: mod}, From: Where{Module: "m"}}
	art := Want{Entrant: Entrant{Name: "From its artifact", Module: mod}, From: Where{Module: "m", Native: "n"}}
	fetch := func(w Want) *Module {
		t.Helper()
		got := f.Fetch(context.Background(), []Want{w})
		if got[0].Err != nil {
			t.Fatalf("%s: %v", w.Name, got[0].Err)
		}
		return got[0].Module
	}
	check := func(when string, compiledN, fromArtifact int) {
		t.Helper()
		if loads[false] != compiledN || loads[true] != fromArtifact {
			t.Fatalf("%s: programs made %d compiled, %d from the artifact; want %d, %d", when, loads[false], loads[true], compiledN, fromArtifact)
		}
	}
	// One of each seated; the one from the artifact stands up while the
	// compiled one sits on: with none kept ready, its program goes, and
	// the compiled one stays while any seat holds it.
	f.Ready = 0
	s1, a1 := fetch(raw), fetch(art)
	f.LetGo(a1)
	a2 := fetch(art)
	check("the artifact's seat let go beside a compiled one", 1, 2)
	s2 := fetch(raw)
	f.LetGo(s1)
	f.LetGo(s1) // again does nothing: s2 still holds it
	s3 := fetch(raw)
	check("one compiled seat of two let go", 1, 2)
	f.LetGo(s2)
	f.LetGo(s3)
	f.LetGo(a2)
	f.LetGo(fetch(raw))
	check("every seat let go", 2, 2)
	// Kept ready: let go of and seated again, nothing is compiled again.
	f.Ready = 2
	s4, a4 := fetch(raw), fetch(art)
	f.LetGo(s4)
	f.LetGo(a4)
	s5, a5 := fetch(raw), fetch(art)
	check("kept ready", 3, 3)
	f.LetGo(s5)
	f.LetGo(a5)
	// A house bot of the same module holds its program for good.
	path := filepath.Join(t.TempDir(), "house.wasm")
	if err := os.WriteFile(path, wasm, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := Load("House", path, ""); err != nil {
		t.Fatal(err)
	}
	f.Ready = 0
	for range 2 {
		f.LetGo(fetch(raw))
	}
	check("a version of a house bot's module let go", 3, 3)
}

// other63 is sha with its last digit changed: always another sha.
func other63(sha string) string {
	if sha[63] == '0' {
		return sha[:63] + "1"
	}
	return sha[:63] + "0"
}

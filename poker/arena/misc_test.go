package arena

import (
	"errors"
	"io/fs"
	"os"
	"sync"
	"testing"
	"testing/fstest"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// TestConcurrentTables: one Program serves bots at several tables at
// once, and each table, chips and every metered figure, is the same as
// when it plays alone: fuel, bytes read and memory are deterministic.
func TestConcurrentTables(t *testing.T) {
	caller, raiserProg := guest(t, "caller", "-tags", "obgl_ring"), guest(t, "raiser", "-tags", "obgl_ring")
	type outcome struct {
		net                           [6]int
		fuel, maxFuel, startFuel, mem uint64
	}
	play := func() (outcome, error) {
		var o outcome
		var bs []*Bot
		defer func() {
			for _, b := range bs {
				b.Close()
			}
		}()
		seats := make([]sdk.Bot, 6)
		for i := range seats {
			p := caller
			if i%2 == 1 {
				p = raiserProg
			}
			b, err := p.Start(Config{Ring: true})
			if err != nil {
				return o, err
			}
			bs, seats[i] = append(bs, b), b
		}
		res, err := playTable(seats, 100, 7)
		if err != nil {
			return o, err
		}
		copy(o.net[:], res.Net)
		for _, b := range bs {
			r := b.Report()
			o.fuel, o.startFuel, o.mem = o.fuel+r.Fuel, o.startFuel+r.StartFuel, o.mem+r.MemoryBytes
			o.maxFuel = max(o.maxFuel, r.MaxDecisionFuel)
		}
		return o, nil
	}
	alone, err := play()
	if err != nil {
		t.Fatal(err)
	}
	native, err := playTable([]sdk.Bot{checkCaller{}, raiser{}, checkCaller{}, raiser{}, checkCaller{}, raiser{}}, 100, 7)
	if err != nil || [6]int(native.Net) != alone.net {
		t.Fatalf("nets %v, native %v (%v)", alone.net, native.Net, err)
	}
	if alone.net == [6]int{} {
		t.Fatal("no chips changed hands")
	}
	var wg sync.WaitGroup
	for range 6 {
		wg.Go(func() {
			got, err := play()
			if err != nil || got != alone {
				t.Errorf("%+v (%v), alone %+v", got, err, alone)
			}
		})
	}
	wg.Wait()
}

func TestFilesMount(t *testing.T) {
	dir := t.TempDir()
	path := dir + "/x"
	if err := os.WriteFile(path, []byte("abc"), 0o644); err != nil {
		t.Fatal(err)
	}
	f := Files{"a.bin": path, "b.bin": path}
	list, err := f.ReadDir(".")
	if err != nil || len(list) != 2 || list[0].Name() != "a.bin" || list[1].Name() != "b.bin" {
		t.Fatalf("ReadDir: %v %v", list, err)
	}
	for _, bad := range []string{"x", "../x", "a.bin/..", "/a.bin"} {
		if _, err := f.Open(bad); err == nil {
			t.Errorf("opened %q", bad)
		}
	}
	info, err := f.Stat("a.bin")
	if err != nil || info.Size() != 3 || info.Name() != "a.bin" {
		t.Fatalf("Stat: %v %v", info, err)
	}
	// Folders, made up from the names: a submitted bot's data.
	nested := Files{"a.bin": path, "t/c.bin": path, "t/u/d.bin": path, "t/u/e.bin": path}
	if err := fstest.TestFS(nested, "a.bin", "t/c.bin", "t/u/d.bin", "t/u/e.bin"); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"t/", "t/x", "u", "t/u/d.bin/x"} {
		if _, err := nested.Open(bad); err == nil {
			t.Errorf("opened %q", bad)
		}
	}
	if info, err := nested.Stat("t/u"); err != nil || !info.IsDir() || info.Name() != "u" {
		t.Errorf("Stat(t/u): %v %v", info, err)
	}
	// A name that begins another's but stops short of its "/" (or of its
	// end) is neither a file nor a folder: /data/a beside a.bin does not exist.
	for _, bad := range []string{"a", "a.b", "t/c", "t/u/d", "t/u/"} {
		if _, err := nested.Open(bad); !errors.Is(err, fs.ErrNotExist) {
			t.Errorf("Open(%q): %v, want not-exist", bad, err)
		}
		if _, err := nested.Stat(bad); !errors.Is(err, fs.ErrNotExist) {
			t.Errorf("Stat(%q): %v, want not-exist", bad, err)
		}
		if _, err := nested.ReadDir(bad); !errors.Is(err, fs.ErrNotExist) {
			t.Errorf("ReadDir(%q): %v, want not-exist", bad, err)
		}
	}
}

func TestLimitsDefaults(t *testing.T) {
	l := Limits{DecisionFuel: 5}.Filled()
	d := DefaultLimits()
	if l.DecisionFuel != 5 || l.MemoryBytes != d.MemoryBytes || l.OutputBytes != d.OutputBytes || l.DecisionTimeout != d.DecisionTimeout {
		t.Fatalf("filled: %+v", l)
	}
}

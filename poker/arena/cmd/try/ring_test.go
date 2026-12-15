package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// ringBuilt builds each guest (a package directory, from this one) as a
// ring module into dir, as <base>.wasm, and a heads-up (ABI 1) caller as
// caller-hu.wasm.
func ringBuilt(t *testing.T, guests ...string) string {
	t.Helper()
	dir := t.TempDir()
	for _, g := range guests {
		wasm, err := session.Build(g)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, filepath.Base(g)+".wasm"), wasm, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	wasm, err := arena.Build("../../testdata/guests/caller")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "caller-hu.wasm"), wasm, 0o644); err != nil {
		t.Fatal(err)
	}
	return dir
}

// withFish plays the test's fish in place of the beginners.
func withFish(t *testing.T, fs []fish) {
	t.Helper()
	was := beginners
	beginners = fs
	t.Cleanup(func() { beginners = was })
}

// The six-seat check, the default: the bot at a table with the five fish,
// and refused if it stops or a decision is played for it.
func TestTryRing(t *testing.T) {
	dir := ringBuilt(t, "../../testdata/guests/caller",
		"../../testdata/guests/panic", "../../testdata/guests/loop", "../../testdata/guests/ctorerr")
	in := func(n string) string { return filepath.Join(dir, n+".wasm") }
	withFish(t, []fish{{"Ann", in("caller"), ""}, {"Bo", in("caller"), ""}, {"Cy", in("caller"), ""},
		{"Di", in("caller"), ""}, {"Ed", in("caller"), ""}})
	var out bytes.Buffer
	if err := run([]string{in("caller"), "-hands", "100"}, &out); err != nil {
		t.Fatalf("caller: %v\n%s", err, out.String())
	}
	s := out.String()
	for _, want := range []string{"chairs: ", "100 hands (stopped: cap)", "your bot: ", "ok: no fault"} {
		if !strings.Contains(s, want) {
			t.Errorf("caller: no %q in\n%s", want, s)
		}
	}
	// The whole field: each fish once, and the bot, in the six chairs.
	seated := map[string]int{}
	for _, n := range strings.Split(chairsOf(s), ", ") {
		seated[n]++
	}
	for _, n := range []string{"You", "Ann", "Bo", "Cy", "Di", "Ed"} {
		if seated[n] != 1 {
			t.Errorf("caller: %s in %d chairs, want 1: %s", n, seated[n], chairsOf(s))
		}
	}
	if strings.Contains(s, "not the beginner field") {
		t.Errorf("caller: a full field called short:\n%s", s)
	}
	for _, c := range []struct{ bot, want string }{
		{"panic", "decisions played for it"},
		{"loop", "STOPPED: decision fuel"},
		{"caller-hu", "STOPPED: abi at loading"},
		{"caller-hu", "build a Go bot with -tags obgl_ring"},
	} {
		out.Reset()
		err := run([]string{in(c.bot), "-hands", "100"}, &out)
		if err == nil || !strings.HasPrefix(err.Error(), "refused: ") || !strings.Contains(out.String(), "REFUSED: ") || !strings.Contains(out.String(), c.want) {
			t.Errorf("%s: error %v, output\n%s", c.bot, err, out.String())
		}
	}
}

// A fish that does not start, or whose data is not there, is left out, and
// its chair drawn from the others; the bot is not refused for it.
func TestTryRingLeavesOutFishThatDoNotStart(t *testing.T) {
	dir := ringBuilt(t, "../../testdata/guests/caller", "../../testdata/guests/ctorerr")
	in := func(n string) string { return filepath.Join(dir, n+".wasm") }
	withFish(t, []fish{{"Ann", in("caller"), ""}, {"Broken", in("ctorerr"), ""}, {"Needy", in("caller"), "needy"}})
	var out bytes.Buffer
	if err := run([]string{in("caller"), "-hands", "50"}, &out); err != nil {
		t.Fatalf("%v\n%s", err, out.String())
	}
	s := out.String()
	chairs := chairsOf(s)
	if !strings.Contains(s, "Broken is left out: it does not start here") || !strings.Contains(s, "Needy is left out: it needs its data") ||
		!strings.Contains(s, "not the beginner field: 1 of the 3 fish play here") ||
		strings.Contains(chairs, "Broken") || strings.Contains(chairs, "Needy") || strings.Count(chairs, "Ann") != 5 {
		t.Errorf("\n%s", s)
	}
	// With its data there, Needy plays.
	fd := t.TempDir()
	if err := os.Mkdir(filepath.Join(fd, "needy"), 0o755); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err := run([]string{in("caller"), "-hands", "50", "-fish-data", fd}, &out); err != nil || strings.Contains(out.String(), "Needy is left out") {
		t.Errorf("with its data: %v\n%s", err, out.String())
	}
	withFish(t, []fish{{"Broken", in("ctorerr"), ""}})
	if err := run([]string{in("caller"), "-hands", "50"}, &out); err == nil || !strings.Contains(err.Error(), "no beginner fish starts") {
		t.Errorf("no fish: %v", err)
	}
}

// ticking is a table clock that moves a second each time it is read.
type ticking struct {
	mu sync.Mutex
	t  time.Time
}

func (c *ticking) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.t = c.t.Add(time.Second)
	return c.t
}

// The table stops at -hands or after -clock of play, 60 s if not given, and
// says which; -clock 0 plays every hand.
func TestTryClock(t *testing.T) {
	dir := ringBuilt(t, "../../testdata/guests/caller")
	in := func(n string) string { return filepath.Join(dir, n+".wasm") }
	withFish(t, []fish{{"Ann", in("caller"), ""}})
	tryClock = &ticking{t: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)}
	t.Cleanup(func() { tryClock = nil })
	var out bytes.Buffer
	for _, c := range []struct {
		args       []string
		want       []string
		clockStops bool
	}{
		{[]string{"-hands", "500"}, []string{"up to 500 hands (or 60 s of play)"}, true},
		{[]string{"-hands", "500", "-clock", "5s"}, []string{"up to 500 hands (or 5 s of play)"}, true},
		{[]string{"-hands", "500", "-clock", "0"}, []string{"up to 500 hands (no clock)", "500 hands (stopped: cap)"}, false},
	} {
		out.Reset()
		if err := run(append([]string{in("caller")}, c.args...), &out); err != nil {
			t.Fatalf("%v: %v\n%s", c.args, err, out.String())
		}
		s := out.String()
		for _, w := range c.want {
			if !strings.Contains(s, w) {
				t.Errorf("%v: no %q in\n%s", c.args, w, s)
			}
		}
		if got := strings.Contains(s, "(stopped: clock)") && strings.Contains(s, "-clock 0 plays them all"); got != c.clockStops {
			t.Errorf("%v: stopped by the clock, with its note: %v, want %v\n%s", c.args, got, c.clockStops, s)
		}
	}
}

// chairsOf is the chairs try printed, "a, b, ...".
func chairsOf(s string) string {
	i := strings.Index(s, "chairs: ")
	if i < 0 {
		return ""
	}
	s = s[i+len("chairs: "):]
	if j := strings.Index(s, "\n"); j >= 0 {
		s = s[:j]
	}
	return s
}

func TestTryFlags(t *testing.T) {
	var out bytes.Buffer
	for _, c := range []struct {
		args []string
		want string
	}{
		{[]string{"bot.wasm", "-seats", "2"}, "flag provided but not defined: -seats"},
		{[]string{"bot.wasm", "-vs", "dove"}, "flag provided but not defined: -vs"},
		{[]string{"bot.wasm", "-hands", "0"}, "-hands 0"},
		{[]string{"bot.wasm", "-clock", "-1s"}, "-clock -1s: whole seconds"},
		{[]string{"bot.wasm", "-clock", "1500ms"}, "-clock 1.5s: whole seconds"},
	} {
		if err := run(c.args, &out); err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%v: error %v, want %q", c.args, err, c.want)
		}
	}
}

// The fish are the session pool's bots, in its order, and their source is
// here (the paths are from poker/arena, where try runs).
func TestBeginnersAreTheSessionPool(t *testing.T) {
	b, err := os.ReadFile("../../../../deploy/cloudrun/session-pool.json")
	if err != nil {
		t.Fatal(err)
	}
	var pool struct {
		Bots []struct{ Name, Data string }
	}
	if err := json.Unmarshal(b, &pool); err != nil {
		t.Fatal(err)
	}
	if len(pool.Bots) != len(beginners) {
		t.Fatalf("%d fish, the session pool has %d", len(beginners), len(pool.Bots))
	}
	for i, f := range beginners {
		if f.name != pool.Bots[i].Name || (f.data == "") != (pool.Bots[i].Data == "") ||
			f.data != "" && filepath.Base(pool.Bots[i].Data) != f.data {
			t.Errorf("fish %d is %+v, the session pool's %+v", i, f, pool.Bots[i])
		}
		if !isDir(filepath.Join("../..", f.path)) {
			t.Errorf("%s: no package at %s", f.name, f.path)
		}
	}
}

// A bot's memory beside its data is the seat less its data, counted
// through links, and none when its data fills the seat.
func TestBeside(t *testing.T) {
	dir := t.TempDir()
	if err := os.MkdirAll(filepath.Join(dir, "w"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "w", "a"), make([]byte, 3000), 0o644); err != nil {
		t.Fatal(err)
	}
	far := filepath.Join(t.TempDir(), "b")
	if err := os.WriteFile(far, make([]byte, 1000), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(far, filepath.Join(dir, "b")); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		dir        string
		seat, want uint64
	}{{"", 1 << 20, 1 << 20}, {dir, 1 << 20, 1<<20 - 4000}, {dir, 4000, 0}, {dir, 3999, 0}} {
		if got, err := beside(c.dir, c.seat); err != nil || got != c.want {
			t.Errorf("beside(%q, %d) = %d, %v; want %d", c.dir, c.seat, got, err, c.want)
		}
	}
	if _, err := beside(filepath.Join(dir, "none"), 1<<20); err == nil {
		t.Error("a data folder that isn't there: no error")
	}
}

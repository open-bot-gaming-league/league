package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// ringBuilt builds each guest (a package directory, from this one) as a
// ring module into dir, as <base>.wasm, and a heads-up shark as
// shark-hu.wasm.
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
	wasm, err := arena.Build("../../guests/shark")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "shark-hu.wasm"), wasm, 0o644); err != nil {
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
	dir := ringBuilt(t, "../../guests/dove", "../../guests/clam", "../../guests/shark",
		"../../testdata/guests/panic", "../../testdata/guests/loop", "../../testdata/guests/ctorerr")
	in := func(n string) string { return filepath.Join(dir, n+".wasm") }
	withFish(t, []fish{{"Dove", in("dove"), ""}, {"Clam", in("clam"), ""}, {"Shark", in("shark"), ""},
		{"Dove2", in("dove"), ""}, {"Clam2", in("clam"), ""}})
	var out bytes.Buffer
	if err := run([]string{in("shark"), "-hands", "100"}, &out); err != nil {
		t.Fatalf("shark: %v\n%s", err, out.String())
	}
	s := out.String()
	for _, want := range []string{"chairs: ", "100 hands (stopped: cap)", "your bot: ", "ok: no fault"} {
		if !strings.Contains(s, want) {
			t.Errorf("shark: no %q in\n%s", want, s)
		}
	}
	// The whole field: each fish once, and the bot, in the six chairs.
	seated := map[string]int{}
	for _, n := range strings.Split(chairsOf(s), ", ") {
		seated[n]++
	}
	for _, n := range []string{"You", "Dove", "Clam", "Shark", "Dove2", "Clam2"} {
		if seated[n] != 1 {
			t.Errorf("shark: %s in %d chairs, want 1: %s", n, seated[n], chairsOf(s))
		}
	}
	if strings.Contains(s, "not the beginner field") {
		t.Errorf("shark: a full field called short:\n%s", s)
	}
	for _, c := range []struct{ bot, want string }{
		{"panic", "decisions played for it"},
		{"loop", "STOPPED: decision fuel"},
		{"shark-hu", "STOPPED: abi at loading"},
		{"shark-hu", "run try with -seats 2"},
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
	dir := ringBuilt(t, "../../guests/dove", "../../guests/shark", "../../testdata/guests/ctorerr")
	in := func(n string) string { return filepath.Join(dir, n+".wasm") }
	withFish(t, []fish{{"Dove", in("dove"), ""}, {"Broken", in("ctorerr"), ""}, {"Needy", in("dove"), "needy"}})
	var out bytes.Buffer
	if err := run([]string{in("shark"), "-hands", "50"}, &out); err != nil {
		t.Fatalf("%v\n%s", err, out.String())
	}
	s := out.String()
	chairs := chairsOf(s)
	if !strings.Contains(s, "Broken is left out: it does not start here") || !strings.Contains(s, "Needy is left out: it needs its data") ||
		!strings.Contains(s, "not the beginner field: 1 of the 3 fish play here") ||
		strings.Contains(chairs, "Broken") || strings.Contains(chairs, "Needy") || strings.Count(chairs, "Dove") != 5 {
		t.Errorf("\n%s", s)
	}
	// With its data there, Needy plays.
	fd := t.TempDir()
	if err := os.Mkdir(filepath.Join(fd, "needy"), 0o755); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err := run([]string{in("shark"), "-hands", "50", "-fish-data", fd}, &out); err != nil || strings.Contains(out.String(), "Needy is left out") {
		t.Errorf("with its data: %v\n%s", err, out.String())
	}
	withFish(t, []fish{{"Broken", in("ctorerr"), ""}})
	if err := run([]string{in("shark"), "-hands", "50"}, &out); err == nil || !strings.Contains(err.Error(), "no beginner fish starts") {
		t.Errorf("no fish: %v", err)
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
		{[]string{"bot.wasm", "-vs", "dove"}, "-vs is for heads-up matches"},
		{[]string{"bot.wasm", "-seats", "2", "-fish-data", "x"}, "-fish-data is for the six-seat table"},
		{[]string{"bot.wasm", "-seats", "3"}, "-seats 3: 6 or 2"},
		{[]string{"bot.wasm", "-hands", "0"}, "-hands 0"},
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

package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/bytecodealliance/wasmtime-go/v51"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// A bot built the way the SDK says (wasmbot.Register, -buildmode=c-shared)
// passes with its ABI version, by default 1 (heads-up) and with -tags
// obgl_ring 2 (which the heads-up host loads too); a module that is valid wasm but not
// a bot, bytes that are not wasm, and a module the host would refuse at
// load (a version it does not speak, a buffer outside memory, a trap in
// obgl_abi) are refused with a one-line reason.
func TestCheck(t *testing.T) {
	for want, tags := range map[int32][]string{1: nil, 2: {"-tags", "obgl_ring"}} {
		wasm, err := arena.Build("../../../engine/sdk/example", tags...)
		if err != nil {
			t.Fatal(err)
		}
		if _, v, err := check(wasm); err != nil || v != want {
			t.Errorf("the SDK example %v: ABI %d, %v; want %d", tags, v, err, want)
		}
	}
	for _, c := range []struct {
		name   string
		wasm   []byte
		reason string
	}{
		{"the empty module", []byte("\x00asm\x01\x00\x00\x00"), "the module does not export "}, // valid, no ABI
		{"nothing", nil, "not a valid WebAssembly module: "},
		{"MZ", []byte("MZ"), "not a valid WebAssembly module: "},
		{"bad section", []byte("\x00asm\x01\x00\x00\x00\x01\xff"), "not a valid WebAssembly module: "},
		{"version 3", guest(t, "(i32.const 3)", 0), "ABI version 3; this host speaks "},
		{"version 0", guest(t, "(i32.const 0)", 0), "ABI version 0; this host speaks "},
		{"obgl_abi traps", guest(t, "unreachable", 0), "wasm trap: "},
		{"buffer outside memory", guest(t, "(i32.const 1)", 0x10001), "the buffer at 0x10001 is not inside memory"},
	} {
		_, _, err := check(c.wasm)
		if err == nil || !strings.HasPrefix(err.Error(), c.reason) || strings.Contains(err.Error(), "\n") {
			t.Errorf("%s: %v, want %q...", c.name, err, c.reason)
		}
	}
}

// With house bots, a ring bot that passes is measured ("memory <bytes>")
// and a heads-up one, which no ring table seats, is not.
func TestMeasureLine(t *testing.T) {
	var house []*session.Module
	for _, a := range []string{"badger", "jaguar"} {
		m, err := session.LoadModule(a + "=../../guests/tgen@../../guests/tgen/animals/" + a)
		if err != nil {
			t.Fatal(err)
		}
		house = append(house, m)
	}
	for tags, want := range map[string]string{"": "memory unmeasured: a heads-up bot", "obgl_ring": "memory "} {
		var flags []string
		if tags != "" {
			flags = []string{"-tags", tags}
		}
		wasm, err := arena.Build("../../../engine/sdk/example", flags...)
		if err != nil {
			t.Fatal(err)
		}
		p, v, err := check(wasm)
		if err != nil {
			t.Fatal(err)
		}
		line, err := measure(p, v, "", house)
		if err != nil || !strings.HasPrefix(line, want) {
			t.Errorf("the SDK example %q: %q, %v; want %q...", tags, line, err, want)
		}
		var peak uint64
		if _, err := fmt.Sscanf(line, "memory %d", &peak); tags != "" && (err != nil || peak == 0) {
			t.Errorf("the SDK example %q: %q is not a peak", tags, line)
		}
	}
}

// The SDK's rules bot, built the way a coach builds it (its rule file
// embedded, -tags obgl_ring), passes as a ring bot and is measured
// against house bots: the path every submitted bot takes. One whose rule
// file has mistakes is refused, naming them.
func TestRulesBot(t *testing.T) {
	wasm, err := arena.Build("../../../engine/sdk/rules/example", "-tags", "obgl_ring")
	if err != nil {
		t.Fatal(err)
	}
	p, v, err := check(wasm)
	if err != nil || v != 2 {
		t.Fatalf("the rules bot: ABI %d, %v; want 2", v, err)
	}
	var house []*session.Module
	for _, a := range []string{"badger", "jaguar"} {
		m, err := session.LoadModule(a + "=../../guests/tgen@../../guests/tgen/animals/" + a)
		if err != nil {
			t.Fatal(err)
		}
		house = append(house, m)
	}
	line, err := measure(p, v, "", house)
	var peak uint64
	if _, scanErr := fmt.Sscanf(line, "memory %d", &peak); err != nil || scanErr != nil || peak == 0 {
		t.Fatalf("the rules bot: %q, %v; want a measured peak", line, err)
	}
	t.Logf("the rules bot: %d bytes of wasm, %s", len(wasm), line)

	// One whose rule file does not parse passes the load-time check but
	// will not start: refused, with every problem and its line.
	if wasm, err = arena.Build("../../../engine/sdk/rules/testdata/badbook", "-tags", "obgl_ring"); err != nil {
		t.Fatal(err)
	}
	if p, v, err = check(wasm); err != nil {
		t.Fatalf("the bad book: %v at the load-time check", err)
	}
	line, err = measure(p, v, "", house)
	var refused *session.Refused
	if !errors.As(err, &refused) || line != "" {
		t.Fatalf("the bad book: %q, %v; want refused", line, err)
	}
	want := []string{
		`it would not start: book.yaml:3:22: rule "open": position: "BUTTON" is not a word for it`,
		`book.yaml:4:11: rule "open": row "limp": "limp" is not an action`,
	}
	got := strings.Split(err.Error(), "\n")
	if len(got) != len(want) || !strings.HasPrefix(got[0], want[0]) || !strings.HasPrefix(got[1], want[1]) {
		t.Errorf("the bad book's refusal:\n%v\nwant lines starting\n%s", err, strings.Join(want, "\n"))
	}
}

// guest is a module with every export the ABI asks for, whose obgl_abi
// runs abi and whose buffer is at buffer.
func guest(t *testing.T, abi string, buffer int) []byte {
	t.Helper()
	wasm, err := wasmtime.Wat2Wasm(guestWat(abi, buffer))
	if err != nil {
		t.Fatal(err)
	}
	return wasm
}

// guestWat is guest's module as text.
func guestWat(abi string, buffer int) string {
	return fmt.Sprintf(`(module
		(memory (export "memory") 2)
		(func (export "_initialize"))
		(func (export "obgl_abi") (result i32) %s)
		(func (export "obgl_buffer") (result i32) (i32.const %d))
		(func (export "obgl_start") (result i64) (i64.const 0))
		(func (export "obgl_act") (param i32) (result i64) (i64.const 0x100000000)))`, abi, buffer)
}

// -data-bytes: a module that starts with more memory than the data leaves
// is refused, saying so (TooLittleMemory); one page less data and it fits.
// None of the module runs: one whose obgl_abi traps, or never returns,
// still gets its answer at once. Bytes that are not wasm are botcheck's
// failure, not a refusal.
func TestFitsBeside(t *testing.T) {
	const page = 64 << 10
	for _, c := range []struct {
		abi     string
		data    uint64
		refused bool
	}{
		{"(i32.const 2)", session.SeatMemory() - 59*page, true},
		{"(i32.const 2)", session.SeatMemory() - 60*page, false},
		{"unreachable", session.SeatMemory() - 60*page, false},
		{"(loop (br 0)) (i32.const 2)", session.SeatMemory() - 59*page, true},
	} {
		wasm, err := wasmtime.Wat2Wasm(strings.Replace(guestWat(c.abi, 0), `(memory (export "memory") 2)`, `(memory (export "memory") 60)`, 1))
		if err != nil {
			t.Fatal(err)
		}
		refused, err := fitsBeside(wasm, c.data)
		if err != nil || c.refused != (refused != "") || c.refused && refused != session.TooLittleMemory(c.data, 60*page) {
			t.Errorf("abi %s, %d bytes of data: %q, %v", c.abi, c.data, refused, err)
		}
	}
	if refused, err := fitsBeside([]byte("MZ"), 0); err == nil || refused != "" {
		t.Errorf("not wasm: %q, %v", refused, err)
	}
}

// -precompile writes the bot's artifact whole, one LoadNative loads
// without compiling; with a module it cannot compile, no file is left.
func TestWriteNative(t *testing.T) {
	wasm, err := arena.Build("../../../engine/sdk/example", "-tags", "obgl_ring")
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	path := filepath.Join(dir, "bot.native")
	if err := writeNative(path, wasm); err != nil {
		t.Fatal(err)
	}
	a, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if _, stale, err := arena.LoadNative(wasm, a); stale != nil || err != nil {
		t.Fatalf("the artifact written did not load: stale %v, %v", stale, err)
	}
	bad := filepath.Join(dir, "bad.native")
	if err := writeNative(bad, []byte("MZ")); err == nil {
		t.Fatal("an artifact for bytes that are not wasm")
	}
	if left, _ := os.ReadDir(dir); len(left) != 1 {
		t.Fatalf("files left behind: %v", left)
	}
}

package arena

import (
	"bytes"
	"fmt"
	"strings"
	"testing"

	"github.com/bytecodealliance/wasmtime-go/v51"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/bots"
)

// net is what a program's bot wins from Shark over a short match.
func net(t *testing.T, p *Program) int {
	t.Helper()
	b, err := p.Start(Config{})
	if err != nil {
		t.Fatal(err)
	}
	defer b.Close()
	res, err := sdk.Match(b, bots.Shark{}, 50, 1)
	if err != nil || b.Fault() != nil {
		t.Fatalf("%v %v", err, b.Fault())
	}
	return res.Net
}

// A module's native artifact loads without compiling and plays as the
// compiled module does.
func TestNativeArtifactLoads(t *testing.T) {
	wasm := buildGuest(t, "shark")
	native, err := Precompile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	p, stale, err := LoadNative(wasm, native)
	if err != nil || stale != nil {
		t.Fatalf("err %v, stale %v", err, stale)
	}
	if p.SHA256() != sum(wasm) {
		t.Fatalf("sha %s", p.SHA256())
	}
	if got, want := net(t, p), net(t, guest(t, "shark")); got != want {
		t.Fatalf("the precompiled module won %d, the compiled one %d", got, want)
	}
	// No artifact: compiled, and nothing is stale.
	if p, stale, err := LoadNative(wasm, nil); err != nil || stale != nil || p == nil {
		t.Fatalf("no artifact: %v %v", err, stale)
	}
}

// An artifact that is not this module's, for this wasmtime and target,
// with the machine code its header names, is not loaded: the module is
// compiled, and why is said.
func TestNativeArtifactRefused(t *testing.T) {
	wasm := buildGuest(t, "shark")
	native, err := Precompile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	other, err := Precompile(buildGuest(t, "dove"))
	if err != nil {
		t.Fatal(err)
	}
	head, code, _ := bytes.Cut(native, []byte("\n\n"))
	swap := func(old, new string) []byte {
		h := strings.Replace(string(head), old, new, 1)
		if h == string(head) {
			t.Fatalf("%q not in the header", old)
		}
		return append([]byte(h+"\n\n"), code...)
	}
	flipped := bytes.Clone(native)
	flipped[len(head)+2+len(code)/2] ^= 0xff
	// Machine code from an engine with other settings, under a header
	// that is right in every other way: wasmtime itself refuses it.
	cfg := wasmtime.NewConfig()
	cfg.SetEpochInterruption(true)
	cfg.SetWasmRelaxedSIMDDeterministic(true)
	if err := cfg.SetTarget(nativeTarget); err != nil {
		t.Fatal(err)
	}
	m, err := wasmtime.NewModule(wasmtime.NewEngineWithConfig(cfg), wasm)
	if err != nil {
		t.Fatal(err)
	}
	nofuel, err := m.Serialize()
	if err != nil {
		t.Fatal(err)
	}
	unfueled := fmt.Appendf(nil, "%s\nmodule %s\nwasmtime %s\ntarget %s\nsha256 %s\n\n%s", nativeMagic, sum(wasm), wasmtimeVersion, nativeTarget, sum(nofuel), nofuel)
	for _, c := range []struct {
		name   string
		native []byte
		why    string
	}{
		{"another module's", other, "is not this module's"},
		{"another wasmtime's", swap("wasmtime "+wasmtimeVersion, "wasmtime github.com/bytecodealliance/wasmtime-go/v50@v50.0.0"), "is not this module's"},
		{"another target's", swap("target "+nativeTarget, "target aarch64-unknown-linux-gnu"), "is not this module's"},
		{"another format's", swap(nativeMagic, "obgl-native 2"), "is not this module's"},
		{"a changed byte", flipped, "machine code's sha256"},
		{"cut short", native[:len(native)-1], "machine code's sha256"},
		{"no header", code, "no header"},
		{"empty", []byte{}, "no header"},
		{"other engine settings", unfueled, "wasmtime refused it"},
	} {
		t.Run(c.name, func(t *testing.T) {
			p, stale, err := LoadNative(wasm, c.native)
			if err != nil {
				t.Fatal(err)
			}
			if stale == nil || !strings.Contains(stale.Error(), c.why) {
				t.Fatalf("stale %v, want %q", stale, c.why)
			}
			if net(t, p) != net(t, guest(t, "shark")) {
				t.Fatal("the compiled fallback plays differently")
			}
		})
	}
}

// Precompile makes artifacts only of modules Compile would accept.
func TestPrecompileChecksTheModule(t *testing.T) {
	if _, err := Precompile([]byte("not wasm")); err == nil || !strings.Contains(err.Error(), "not a valid WebAssembly module") {
		t.Fatalf("not wasm: %v", err)
	}
	// A module with no exports.
	empty := []byte("\x00asm\x01\x00\x00\x00")
	if _, err := Precompile(empty); err == nil || !strings.Contains(err.Error(), "does not export") {
		t.Fatalf("empty module: %v", err)
	}
	// And LoadNative checks a module it loads as Compile does, artifact or not.
	cfg := engineConfig()
	if err := cfg.SetTarget(nativeTarget); err != nil {
		t.Fatal(err)
	}
	m, err := wasmtime.NewModule(wasmtime.NewEngineWithConfig(cfg), empty)
	if err != nil {
		t.Fatal(err)
	}
	code, err := m.Serialize()
	if err != nil {
		t.Fatal(err)
	}
	native := fmt.Appendf(nil, "%s\nmodule %s\nwasmtime %s\ntarget %s\nsha256 %s\n\n%s", nativeMagic, sum(empty), wasmtimeVersion, nativeTarget, sum(code), code)
	if _, stale, err := LoadNative(empty, native); stale != nil || err == nil || !strings.Contains(err.Error(), "does not export") {
		t.Fatalf("an artifact of a module with no exports: stale %v, err %v", stale, err)
	}
}

package arena

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"runtime/debug"
	"strings"

	"github.com/bytecodealliance/wasmtime-go/v51"
)

// A native artifact is a module compiled to machine code ahead of time, by
// Precompile, so a process that starts with it skips the compile: the
// house bots' modules are precompiled when the image is built, and loading
// one takes milliseconds where compiling it takes seconds on one vCPU.
//
// wasmtime runs an artifact's machine code as it is: it checks the
// artifact's wasmtime version and engine settings, not its contents (a
// byte changed inside one loads without error). So only artifacts this
// league compiled itself are ever loaded, never one a coach sends, and
// each carries a header that LoadNative checks before wasmtime sees it:
//
//	obgl-native 1
//	module <sha256 of the wasm>
//	wasmtime <wasmtime-go module version>
//	target <target triple>
//	sha256 <sha256 of the machine code that follows>
//	<blank line>
//	<wasmtime's serialized module>
//
// The machine code is compiled for nativeTarget with no CPU features
// beyond the baseline, so an artifact built on one x86-64 machine loads on
// any other.

// nativeTarget is the target triple artifacts are compiled for. Setting it
// turns off wasmtime's detection of the build machine's CPU features.
const nativeTarget = "x86_64-unknown-linux-gnu"

const nativeMagic = "obgl-native 1"

// maxHeader is the longest header LoadNative reads.
const maxHeader = 1024

// wasmtimeVersion is the wasmtime-go module this binary was built with, or
// "" if the build does not record it (then no artifact is made or loaded).
var wasmtimeVersion = func() string {
	bi, ok := debug.ReadBuildInfo()
	if !ok {
		return ""
	}
	for _, d := range bi.Deps {
		if strings.HasPrefix(d.Path, "github.com/bytecodealliance/wasmtime-go/") {
			if d.Replace != nil {
				return ""
			}
			return d.Path + "@" + d.Version
		}
	}
	return ""
}()

// Precompile compiles a bot module for nativeTarget and returns it as a
// native artifact, after the same checks Compile makes.
func Precompile(wasm []byte) ([]byte, error) {
	if wasmtimeVersion == "" {
		return nil, errors.New("arena: this binary does not record its wasmtime version, so it cannot make a native artifact")
	}
	cfg := engineConfig()
	if err := cfg.SetTarget(nativeTarget); err != nil {
		return nil, fmt.Errorf("arena: target %s: %w", nativeTarget, err)
	}
	m, err := wasmtime.NewModule(wasmtime.NewEngineWithConfig(cfg), wasm)
	if err != nil {
		return nil, fmt.Errorf("arena: not a valid WebAssembly module: %w", err)
	}
	if err := checkModule(m); err != nil {
		return nil, err
	}
	code, err := m.Serialize()
	if err != nil {
		return nil, fmt.Errorf("arena: serialize: %w", err)
	}
	var b bytes.Buffer
	fmt.Fprintf(&b, "%s\nmodule %s\nwasmtime %s\ntarget %s\nsha256 %s\n\n", nativeMagic, sum(wasm), wasmtimeVersion, nativeTarget, sum(code))
	b.Write(code)
	return b.Bytes(), nil
}

// LoadNative is Compile(wasm), taken from native, the module's artifact,
// when the artifact is for this module, this wasmtime and nativeTarget,
// and its machine code is what its header says. Otherwise it compiles
// wasm, and stale says why the artifact was not used. With no artifact
// (native nil) it compiles, and stale is nil.
func LoadNative(wasm, native []byte) (p *Program, stale, err error) {
	if native == nil {
		p, err := Compile(wasm)
		return p, nil, err
	}
	m, stale := deserialize(wasm, native)
	if stale != nil {
		p, err := Compile(wasm)
		return p, stale, err
	}
	if err := checkModule(m); err != nil {
		return nil, nil, err
	}
	return &Program{module: m, sha256: sum(wasm)}, nil, nil
}

// deserialize is native's module, or why it is not wasm's for this binary.
func deserialize(wasm, native []byte) (*wasmtime.Module, error) {
	if wasmtimeVersion == "" {
		return nil, errors.New("this binary does not record its wasmtime version")
	}
	// The header is a few lines of text: look for its end only near the start.
	head, code, ok := bytes.Cut(native[:min(len(native), maxHeader)], []byte("\n\n"))
	if !ok || !bytes.HasPrefix(head, []byte("obgl-native ")) {
		return nil, errors.New("no header")
	}
	code = native[len(head)+2:]
	want := fmt.Sprintf("%s\nmodule %s\nwasmtime %s\ntarget %s\nsha256 ", nativeMagic, sum(wasm), wasmtimeVersion, nativeTarget)
	if !strings.HasPrefix(string(head), want) {
		return nil, fmt.Errorf("its header %q is not this module's for %s, %s", head, wasmtimeVersion, nativeTarget)
	}
	if got := string(head[len(want):]); got != sum(code) {
		return nil, fmt.Errorf("its machine code's sha256 is %s, not %s", sum(code), got)
	}
	rt, err := shared()
	if err != nil {
		return nil, err
	}
	m, err := wasmtime.NewModuleDeserialize(rt.engine, code)
	if err != nil {
		return nil, fmt.Errorf("wasmtime refused it: %w", err)
	}
	return m, nil
}

func sum(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

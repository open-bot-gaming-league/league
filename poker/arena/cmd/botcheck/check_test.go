package main

import (
	"fmt"
	"strings"
	"testing"

	"github.com/bytecodealliance/wasmtime-go/v51"

	"github.com/open-bot-gaming-league/league/poker/arena"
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
		if v, err := check(wasm); err != nil || v != want {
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
		_, err := check(c.wasm)
		if err == nil || !strings.HasPrefix(err.Error(), c.reason) || strings.Contains(err.Error(), "\n") {
			t.Errorf("%s: %v, want %q...", c.name, err, c.reason)
		}
	}
}

// guest is a module with every export the ABI asks for, whose obgl_abi
// runs abi and whose buffer is at buffer.
func guest(t *testing.T, abi string, buffer int) []byte {
	t.Helper()
	wasm, err := wasmtime.Wat2Wasm(fmt.Sprintf(`(module
		(memory (export "memory") 2)
		(func (export "_initialize"))
		(func (export "obgl_abi") (result i32) %s)
		(func (export "obgl_buffer") (result i32) (i32.const %d))
		(func (export "obgl_start") (result i64) (i64.const 0))
		(func (export "obgl_act") (param i32) (result i64) (i64.const 0x100000000)))`, abi, buffer))
	if err != nil {
		t.Fatal(err)
	}
	return wasm
}

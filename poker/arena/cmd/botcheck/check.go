package main

import (
	"errors"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// check is the module's ABI version if wasm can be run as a bot, or why
// not. It is the arena's own check (arena.Compile: valid wasm, WASI
// preview 1 imports only, the guest ABI's exports), and then the module
// loaded as far as the host reads its ABI version and buffer
// (Program.CheckABI), at a heads-up table, where a module of either
// version loads: abi.VersionHeadsUp plays heads-up only, abi.Version at a
// ring table too. Passing means only that this load-time preflight passed:
// obgl_start and every later call can still fault. The reason is one
// line, without the package prefix.
func check(wasm []byte) (int32, error) {
	p, err := arena.Compile(wasm)
	var v int32
	if err == nil {
		var f *arena.Fault
		if v, f, err = p.CheckABI(false); err == nil && f != nil {
			err = errors.New(f.Detail)
		}
	}
	if err == nil {
		return v, nil
	}
	line, _, _ := strings.Cut(strings.TrimSpace(err.Error()), "\n")
	return 0, errors.New(strings.TrimPrefix(line, "arena: "))
}

package main

import (
	"errors"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// check is why wasm cannot be run as a bot, or nil. It is the arena's own
// check (arena.Compile: valid wasm, WASI preview 1 imports only, the guest
// ABI's exports), and then the module loaded as far as the host reads its
// ABI version and buffer (Program.CheckABI), at a heads-up table as a
// submitted bot plays. Passing means only that this load-time preflight
// passed: obgl_start and every later call can still fault. The reason is
// one line, without the package prefix.
func check(wasm []byte) error {
	p, err := arena.Compile(wasm)
	if err == nil {
		var f *arena.Fault
		if f, err = p.CheckABI(false); err == nil && f != nil {
			err = errors.New(f.Detail)
		}
	}
	if err == nil {
		return nil
	}
	line, _, _ := strings.Cut(strings.TrimSpace(err.Error()), "\n")
	return errors.New(strings.TrimPrefix(line, "arena: "))
}

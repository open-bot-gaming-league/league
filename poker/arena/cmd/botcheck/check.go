package main

import (
	"errors"
	"fmt"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot/abi"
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
func check(wasm []byte) (*arena.Program, int32, error) {
	p, err := arena.Compile(wasm)
	var v int32
	if err == nil {
		var f *arena.Fault
		if v, f, err = p.CheckABI(false); err == nil && f != nil {
			err = errors.New(f.Detail)
		}
	}
	if err == nil {
		return p, v, nil
	}
	line, _, _ := strings.Cut(strings.TrimSpace(err.Error()), "\n")
	return nil, 0, errors.New(strings.TrimPrefix(line, "arena: "))
}

// measure is a checked bot's memory line: "memory <bytes>", its peak at a
// table against house (session.Measure) with its data in dataDir, or
// "memory unmeasured: <why>" for a bot that has none (a heads-up bot,
// which a ring table does not seat; one that stopped). err is a
// *session.Refused for a bot that cannot play (it would not start, or ran
// out of memory), else the measurement's own failure.
func measure(p *arena.Program, v int32, dataDir string, house []*session.Module) (string, error) {
	if v != abi.Version {
		return "memory unmeasured: a heads-up bot, which plays no ring table", nil
	}
	m, why, err := session.Measure(p, dataDir, house)
	switch {
	case err != nil:
		return "", err
	case why != "":
		return "memory unmeasured: " + strings.ReplaceAll(why, "\n", " "), nil
	}
	return fmt.Sprintf("memory %d", m.Peak), nil
}

// fitsBeside says whether the module wasm, a six-seat bot the ordinary
// check has passed, fits beside data bytes of data (session.Fits): ""
// if it does, else why not (session.TooLittleMemory). It compiles the
// module and runs none of it, so nothing it does can time out or fault
// here; err is only botcheck's own failure (a module it cannot compile).
func fitsBeside(wasm []byte, data uint64) (refused string, err error) {
	p, err := arena.Compile(wasm)
	if err != nil {
		return "", err
	}
	var r *session.Refused
	if err := session.Fits(p, data); errors.As(err, &r) {
		return r.Reason, nil
	} else if err != nil {
		return "", err
	}
	return "", nil
}

// Command botcheck says whether a WebAssembly module can be submitted as a
// bot: the check the league's server runs on every submission before it
// keeps it.
//
//	botcheck [-house Name=path@datadir ... [-native dir] [-data dir]] bot.wasm     (or - for standard input)
//	botcheck -precompile out.native bot.wasm
//	botcheck -data-bytes N bot.wasm
//
// Exit 0: it can, and standard output says its ABI version in one line,
// "abi 1" (a heads-up bot) or "abi 2" (one that plays at a ring table
// too). Exit 1: it cannot, and why, in one line on standard error. Exit
// 2: botcheck itself failed (no file, bad arguments, a house bot or the
// data that would not load).
//
// With house bots (-house, as many as wanted: each a ring module and its
// data, as session.LoadHouse reads them, from -native's artifacts if
// there), a bot that can be submitted is also measured: it plays a short
// table against them with its data (-data, a folder; none if not given)
// (session.Measure), and a second line says the most memory it used,
// "memory <bytes>", or why it has no measurement, "memory unmeasured:
// <why>". A bot that cannot play there cannot be submitted: exit 1, with
// why on standard error. One whose constructor returns an error (such as a
// rules bot whose rule file does not parse) says "it would not start: "
// and the bot's own error, every line of it; one that stops near its
// memory limit (all a table gives it) saying it ran out, or whose module
// starts with more memory than its data leaves, says so
// (session.OutOfMemory, session.TooLittleMemory). Any other fault (a
// trap, near the memory cap or not) is not a refusal: the bot is
// unmeasured.
// Only a six-seat bot that is measured gets this check (not a heads-up
// one, nor one whose data is not staged).
//
// With -data-bytes N (N >= 0, the size of a six-seat bot's data),
// botcheck only says whether the module fits beside that much data
// (session.Fits), for a module the ordinary check has already passed: it
// compiles the module and compares the memory it starts with against what
// N bytes of data leave, running none of it (no ABI preflight, no table).
// Exit 0: it fits. Exit 3: it does not, and why on standard error
// (session.TooLittleMemory). Exit 2: botcheck could not say (a module it
// cannot compile, bad arguments). These outcomes are this mode's own, so
// a caller never takes a failure for a refusal.
//
// With -precompile, a bot that can be submitted is also compiled to
// machine code, and its native artifact (arena.Precompile) written to the
// file given, so a session job can load it without compiling it (the
// league stores it beside the module; the coach never supplies one). Exit
// 2 if it cannot be written; the bot is not measured then.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// specs is a flag given any number of times.
type specs []string

func (s *specs) String() string     { return fmt.Sprint(*s) }
func (s *specs) Set(v string) error { *s = append(*s, v); return nil }

func main() {
	var house specs
	flag.Var(&house, "house", "a house bot to measure against, Name=path.wasm@datadir (any number)")
	native := flag.String("native", "", "the house bots' precompiled artifacts (the image's)")
	data := flag.String("data", "", "the bot's data folder, to measure it with")
	precompile := flag.String("precompile", "", "write the bot's native artifact to this file")
	dataBytes := flag.Int64("data-bytes", -1, "only say whether the module fits beside this many bytes of data: exit 0 it does, 3 it does not")
	flag.Usage = func() {
		fmt.Fprintln(os.Stderr, "usage: botcheck [-house Name=path@datadir ... [-native dir] [-data dir] | -precompile out.native | -data-bytes N] bot.wasm | -")
	}
	flag.Parse()
	if flag.NArg() != 1 || (len(house) == 0 && (*native != "" || *data != "")) || (*precompile != "" && len(house) > 0) ||
		(*dataBytes >= 0 && (len(house) > 0 || *precompile != "")) {
		flag.Usage()
		os.Exit(2)
	}
	var wasm []byte
	var err error
	if flag.Arg(0) == "-" {
		wasm, err = io.ReadAll(os.Stdin)
	} else {
		wasm, err = os.ReadFile(flag.Arg(0))
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	if *dataBytes >= 0 {
		refused, err := fitsBeside(wasm, uint64(*dataBytes))
		switch {
		case err != nil:
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		case refused != "":
			fmt.Fprintln(os.Stderr, refused)
			os.Exit(3)
		}
		fmt.Println("fits")
		return
	}
	p, v, err := check(wasm)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	if *precompile != "" {
		if err := writeNative(*precompile, wasm); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
	}
	if len(house) == 0 {
		fmt.Printf("abi %d\n", v)
		return
	}
	var mods []*session.Module
	for _, spec := range house {
		var m *session.Module
		if *native != "" {
			m, err = session.LoadHouse(spec, *native)
		} else {
			m, err = session.LoadModule(spec)
		}
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
		mods = append(mods, m)
	}
	line, err := measure(p, v, *data, mods)
	var refused *session.Refused
	switch {
	case errors.As(err, &refused):
		fmt.Fprintln(os.Stderr, refused)
		os.Exit(1)
	case err != nil:
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	fmt.Printf("abi %d\n%s\n", v, line)
}

// writeNative writes wasm's native artifact to path, whole or not at all.
func writeNative(path string, wasm []byte) error {
	a, err := arena.Precompile(wasm)
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".native-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err := tmp.Write(a); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}

// Command bot submits your bot to the league, lists the ones you have
// submitted, and reports how their sessions went. A submitted bot is a WebAssembly module (your bot built with
// GOOS=wasip1) and, if it reads any, a folder of data files: at most 64 MB
// of module, and less than 1 GiB of data (a seat holds the bot's memory
// and its data together, 1 GiB). The league checks the module and keeps it
// as a version of the bot by that name, numbered as you say (-version
// MAJOR.MINOR.PATCH: a name's number names one set of files, so a number
// it has is refused with other files); submit waits for that answer.
//
// Every submission of a six-seat bot plays a session (-size: 10,000
// hands, the default, for 100 credits, or 100,000 for 900), and is paid
// for as the league accepts it: with too few credits it is refused, and
// nothing is kept. To play a version the league has again, run submit
// without -wasm: a new session for it (its highest-numbered version, or -version),
// paid for the same way, with nothing uploaded. A version is submitted to a division
// (-division, always given: on a submit without -wasm, the version's), and keeps it:
//
//   - beginner: it plays the five beginner fish.
//   - practice: it plays bots other coaches have entered in League, with
//     beginner fish in the seats until enough other coaches have League
//     bots. It never defends.
//   - league: the same as practice, and for 7 days after the
//     league accepts it, it also defends in other coaches' sessions if it
//     is a six-seat build. One
//     bot per coach at any session table. A League entry can't be
//     withdrawn.
//
// To choose differently, submit again: files the league has are not sent
// twice.
//
//	go run ./sdk/cmd/bot submit -name mybot -version 1.0.3 -wasm bot.wasm [-data dir] -division beginner|practice|league [-size 10000|100000]
//	go run ./sdk/cmd/bot submit -name mybot [-version 1.0.3] -division beginner|practice|league [-size 10000|100000]   # play it again
//	go run ./sdk/cmd/bot list
//	go run ./sdk/cmd/bot status SUBMISSION   # where a submission stands
//	go run ./sdk/cmd/bot report [-log] [-seat NAME] SESSION   # how a session went: its result and each opponent
//
// It builds nothing: it uploads what you give it. The program token comes
// from OBGL_TOKEN or obgl-token.txt (sdk.FindToken); OBGL_TABLE
// names another league server. Output is one plain line a step. A failed
// upload can be resumed: run the same submit again, and it sends only what
// the league does not have yet.
//
// Run it from poker/engine, the Go module's root.
package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	var err error
	switch os.Args[1] {
	case "submit":
		err = submit(ctx, os.Args[2:])
	case "list":
		err = list(ctx, os.Args[2:])
	case "status":
		err = status(ctx, os.Args[2:])
	case "report":
		err = report(ctx, os.Args[2:])
	default:
		usage()
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "bot:", sdk.Plain(err.Error())) // a server's or a bot's words: printable
		os.Exit(1)
	}
}

// divisionHelp is -division's: what each division is (sdk.Divisions; Your bots' help says the same).
const divisionHelp = `the division the version plays in, fixed once submitted (required; without -wasm,
the division of the version to play):
beginner: it plays the five beginner fish.
practice: it plays bots other coaches have entered in League, with beginner
  fish in the seats until enough other coaches have League bots. It never defends.
league: the same as practice, and for 7 days after the league accepts it, it
  also defends in other coaches' sessions. One bot per coach at any session
  table. A League entry can't be withdrawn.
To choose differently, submit again.`

func usage() {
	fmt.Fprintln(os.Stderr, "usage: bot submit -name NAME -version MAJOR.MINOR.PATCH -wasm FILE [-data DIR] -division beginner|practice|league [-size 10000|100000]\n       bot submit -name NAME [-version MAJOR.MINOR.PATCH] -division beginner|practice|league [-size 10000|100000]\n       bot list\n       bot status SUBMISSION\n       bot report [-log] [-seat NAME] SESSION")
	os.Exit(2)
}

func league() (*sdk.Table, error) {
	t, err := sdk.TableFromEnv()
	if err != nil {
		return nil, err
	}
	if t.Token == "" {
		_, err := sdk.FindToken()
		return nil, err
	}
	return t, nil
}

func submit(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("submit", flag.ExitOnError)
	name := fs.String("name", "", "the bot's name: lowercase letters, digits and '-'")
	wasm := fs.String("wasm", "", "the bot's WebAssembly module; leave it out to play a version you submitted before")
	data := fs.String("data", "", "a folder of data files the bot reads (optional)")
	division := fs.String("division", "", divisionHelp)
	size := fs.Int("size", 0, "the hands its session aims for: 10000 (the default, 100 credits) or 100000 (900 credits)")
	version := fs.String("version", "", "the version's number, MAJOR.MINOR.PATCH (e.g. 1.0.3): required with -wasm;\n"+
		"without -wasm, the version to play (default: the highest number; one submitted before versions had numbers: the N of its vN)")
	fs.Parse(args)
	if *name == "" || fs.NArg() > 0 {
		usage()
	}
	t, err := league()
	if err != nil {
		return err
	}
	if *wasm == "" {
		// The same command for a version the league has: a session, with no upload.
		if *data != "" {
			return fmt.Errorf("-data goes with -wasm: a version keeps the files it was submitted with")
		}
		opt := sdk.SessionOptions{Bot: *name, Division: *division, Version: *version, Size: *size}
		if n, err := strconv.Atoi(*version); err == nil && n > 0 {
			opt.Version, opt.Number = "", n // a version from before semvers, by the league's number
		}
		s, err := t.StartSession(ctx, opt)
		if err != nil {
			return err
		}
		fmt.Printf("session %s: %s, and paid for; its report: %s\n", s.Session, s.State, s.URL)
		return nil
	}
	if *version == "" {
		return fmt.Errorf("-version MAJOR.MINOR.PATCH goes with -wasm: the number the new version is shown by (e.g. 1.0.3)")
	}
	v, err := t.SubmitBot(ctx, sdk.SubmitOptions{Name: *name, Semver: *version, Wasm: *wasm, DataDir: *data, Division: *division, Size: *size, Log: func(s string) { fmt.Println(s) }})
	if err != nil {
		return err
	}
	fmt.Println("submitted:", v)
	return nil
}

func list(ctx context.Context, args []string) error {
	if len(args) > 0 {
		usage()
	}
	t, err := league()
	if err != nil {
		return err
	}
	bots, err := t.Bots(ctx)
	if err != nil {
		return err
	}
	if len(bots) == 0 {
		fmt.Println("no bots submitted yet: go run ./sdk/cmd/bot submit -name NAME -version 1.0.0 -wasm FILE -division beginner")
	}
	for _, v := range bots {
		fmt.Println(v)
	}
	return nil
}

func status(ctx context.Context, args []string) error {
	if len(args) != 1 {
		usage()
	}
	t, err := league()
	if err != nil {
		return err
	}
	s, err := t.Submission(ctx, args[0])
	if err != nil {
		return err
	}
	switch s.State {
	case "checking":
		fmt.Printf("submission %s (%s): checking, since %s\n", s.ID, s.Name, time.Unix(s.RequestedAt, 0).UTC().Format("2006-01-02 15:04 UTC"))
	case "finalized":
		fmt.Printf("submission %s: accepted: %v\n", s.ID, s.Bot)
		if s.Note != "" {
			fmt.Printf("note: %s\n", s.Note)
		}
		if s.SessionID != "" {
			fmt.Printf("session %s\n", s.SessionID)
		}
	case "rejected":
		fmt.Printf("submission %s (%s): refused: %s\n", s.ID, s.Name, strings.Join(s.Problems, "; "))
	case "open":
		fmt.Printf("submission %s (%s): open: not finalized yet (run the same submit again)\n", s.ID, s.Name)
	default:
		fmt.Printf("submission %s (%s): %s\n", s.ID, s.Name, s.State)
	}
	return nil
}

// report prints a session of yours as its page reads it (sdk.SessionReport.Lines);
// with -log, its whole log after.
func report(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("report", flag.ExitOnError)
	all := fs.Bool("log", false, "print the session's whole log too: a line for each thing its tables' records say happened")
	seat := fs.String("seat", "", "the seat whose boards to print, one of yours in it (default: the first)")
	fs.Parse(args)
	if fs.NArg() != 1 {
		usage()
	}
	t, err := league()
	if err != nil {
		return err
	}
	r, err := t.SessionReport(ctx, fs.Arg(0), *seat)
	if err != nil {
		return err
	}
	for _, l := range r.Lines() {
		fmt.Println(l)
	}
	if *all {
		for _, l := range r.Log {
			fmt.Println("log:", sdk.Plain(l.Text))
		}
	}
	return nil
}

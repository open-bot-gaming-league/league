package main

import (
	"bytes"
	"context"
	"encoding/json"
	"log"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// fetchLogged fetches one bot, the animals' module with a custom section
// named tag added (a module of its own sha, so no earlier load in this
// process has compiled it), with native as the image's artifacts, and
// answers it and its "bot" log line. With art, its artifact is put in
// native first.
func fetchLogged(t *testing.T, tag, native string, art bool, coach string) (*session.Module, map[string]any) {
	t.Helper()
	m, l, _ := fetchWith(t, fetchCase{tag: tag, native: native, art: art, coach: coach})
	return m, l
}

// fetchCase is one bot to fetch (fetchWith): fetchLogged's, and with
// league, what the plan message gives as the league's artifact of its
// module (served from the bucket; nil: none given; mangle changes it
// first); with plant, a valid artifact put where a coach's module lands,
// beside it.
type fetchCase struct {
	tag, native string
	art         bool
	coach       string
	league      bool
	mangle      func(wasm, a []byte) []byte
	gone        bool // the league's artifact given, but not in the bucket
	elsewhere   bool // the league's artifact given somewhere not beside its module
	plant       bool
}

func tagged(t *testing.T, tag string) []byte {
	t.Helper()
	wasm, err := os.ReadFile(tgenWasm(t))
	if err != nil {
		t.Fatal(err)
	}
	return append(append(bytes.Clone(wasm), 0, byte(1+len(tag)), byte(len(tag))), tag...)
}

// fetchWith is fetchLogged for a fetchCase, and what the session package
// logged (where a stale artifact is told).
func fetchWith(t *testing.T, fc fetchCase) (*session.Module, map[string]any, string) {
	t.Helper()
	p, b, files := queued(t, 1, 10)
	var msg planMessage
	if err := json.Unmarshal(b, &msg); err != nil {
		t.Fatal(err)
	}
	wasm := tagged(t, fc.tag)
	path := filepath.Join(t.TempDir(), "bot.wasm")
	if err := os.WriteFile(path, wasm, 0o644); err != nil {
		t.Fatal(err)
	}
	e := session.Entrant{Name: "Bot", Module: session.ModuleSHA(wasm), Data: p.Challenger.Data}
	files.local["bots/modules/"+fc.tag] = path
	msg.Modules[e.Module] = "gs://bots/modules/" + fc.tag
	a, err := arena.Precompile(wasm)
	if err != nil {
		t.Fatal(err)
	}
	if fc.art {
		if err := os.WriteFile(filepath.Join(fc.native, session.NativeName(wasm)), a, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	work := t.TempDir()
	if fc.plant {
		for _, at := range []string{filepath.Join(work, "modules", e.Module+".native"), filepath.Join(work, "modules", e.Module+".wasm.native")} {
			os.MkdirAll(filepath.Dir(at), 0o755)
			if err := os.WriteFile(at, a, 0o644); err != nil {
				t.Fatal(err)
			}
		}
	}
	natives := map[string]string{}
	if fc.league {
		if fc.mangle != nil {
			a = fc.mangle(wasm, a)
		}
		at := filepath.Join(t.TempDir(), "league.native")
		if err := os.WriteFile(at, a, 0o644); err != nil {
			t.Fatal(err)
		}
		where := msg.Modules[e.Module] + ".native"
		if fc.elsewhere {
			where = "gs://bots/native/" + fc.tag
		}
		if !fc.gone {
			files.local[strings.TrimPrefix(where, "gs://")] = at
		}
		natives[e.Module] = where
	}
	var out, said bytes.Buffer
	log.SetOutput(&said)
	defer log.SetOutput(os.Stderr)
	c := fetcher{files: files, work: work, native: fc.native, now: time.Now, log: slog.New(slog.NewJSONHandler(&out, nil))}
	mods, err := fetch(context.Background(), c, msg.Modules, msg.Data, natives, []session.Entrant{e}, fc.coach)
	if err != nil {
		t.Fatal(err)
	}
	var line map[string]any
	for _, l := range bytes.Split(bytes.TrimSpace(out.Bytes()), []byte("\n")) {
		var m map[string]any
		if err := json.Unmarshal(l, &m); err != nil {
			t.Fatal(err)
		}
		if m["msg"] == "bot" {
			if line != nil {
				t.Fatal("two bot lines for one bot")
			}
			line = m
		}
	}
	return mods["Bot"], line, said.String() + out.String()
}

// With the image's artifacts, a module precompiled there loads from its
// artifact; one not there, or with no artifacts given, is compiled. Each
// way the bot's times are logged, in order.
func TestFetchLoadsTheImagesArtifactsAndLogsEachBotsTimes(t *testing.T) {
	for _, c := range []struct {
		tag         string
		native      string
		art         bool
		precompiled bool
	}{{"withart", t.TempDir(), true, true}, {"noart", t.TempDir(), false, false}, {"nodir", "", false, false}} {
		m, l := fetchLogged(t, c.tag, c.native, c.art, "Coach")
		if m.Precompiled != c.precompiled || l == nil || l["precompiled"] != c.precompiled {
			t.Fatalf("%s: precompiled %v, logged %v", c.tag, m.Precompiled, l)
		}
		var at []time.Time
		for _, k := range []string{"fetch_start", "fetched", "loaded"} {
			s, _ := l[k].(string)
			v, err := time.Parse(time.RFC3339Nano, s)
			if err != nil {
				t.Fatalf("%s: %s %q", c.tag, k, s)
			}
			at = append(at, v)
		}
		if at[1].Before(at[0]) || at[2].Before(at[1]) {
			t.Fatalf("%s: times out of order %v", c.tag, l)
		}
	}
}

// The coach's bot is compiled from its wasm even when the image has an
// artifact for its exact bytes, and whichever loaded that sha first.
func TestFetchNeverLoadsAnArtifactForTheCoach(t *testing.T) {
	native := t.TempDir()
	m, l := fetchLogged(t, "coachfirst", native, true, "Bot")
	if m.Precompiled || l["precompiled"] != false {
		t.Fatalf("the coach's bot loaded the image's artifact: %v", l)
	}
	if m, _ := fetchLogged(t, "housefirst", native, true, ""); !m.Precompiled {
		t.Fatal("a house bot with its artifact was compiled")
	}
	// the same bytes again, now as the coach's: the house bot's program is not reused
	if m, l := fetchLogged(t, "housefirst", native, true, "Bot"); m.Precompiled || l["precompiled"] != false {
		t.Fatalf("the coach's bot got the house bot's program: %v", l)
	}
}

// The coach's bot loads from the artifact the league made of its module,
// when the plan message gives one; and is compiled from its wasm when the
// artifact is for another wasmtime or target (the artifact's key and this
// binary's are logged), for another module, did not come down, or is
// given anywhere but beside its module.
func TestFetchLoadsTheLeaguesArtifactForTheCoach(t *testing.T) {
	m, l, _ := fetchWith(t, fetchCase{tag: "league", native: t.TempDir(), coach: "Bot", league: true})
	if !m.Precompiled || l["precompiled"] != true || l["artifact"] != "league" {
		t.Fatalf("the coach's bot did not load the league's artifact: %v", l)
	}
	header := func(old, new string) func(wasm, a []byte) []byte {
		return func(_, a []byte) []byte { return bytes.Replace(a, []byte(old), []byte(new), 1) }
	}
	for _, c := range []struct {
		tag    string
		mangle func(wasm, a []byte) []byte
		gone   bool
		said   []string
	}{
		{"oldwasmtime", header("\nwasmtime github.com/bytecodealliance/wasmtime-go/v51@", "\nwasmtime github.com/bytecodealliance/wasmtime-go/v50@"),
			false, []string{"its native artifact was not used", "wasmtime-go/v50@", "wasmtime-go/v51@"}},
		{"othertarget", header("\ntarget x86_64-unknown-linux-gnu\n", "\ntarget aarch64-unknown-linux-gnu\n"),
			false, []string{"its native artifact was not used", "aarch64-unknown-linux-gnu", "x86_64-unknown-linux-gnu"}},
		{"othermodule", func(_, _ []byte) []byte {
			a, err := arena.Precompile(tagged(t, "someoneelse"))
			if err != nil {
				t.Fatal(err)
			}
			return a
		}, false, []string{"its native artifact was not used", "is not this module's"}},
		{"notdown", nil, true, []string{"the league's artifact did not come down"}},
		{"elsewhere", nil, false, []string{"the coach's artifact is not beside its module"}},
	} {
		m, l, said := fetchWith(t, fetchCase{tag: c.tag, native: t.TempDir(), coach: "Bot", league: true, mangle: c.mangle, gone: c.gone,
			elsewhere: c.tag == "elsewhere"})
		if m.Precompiled || l["precompiled"] != false {
			t.Fatalf("%s: loaded from the artifact: %v", c.tag, l)
		}
		for _, s := range c.said {
			if !strings.Contains(said, s) {
				t.Errorf("%s: the log does not say %q:\n%s", c.tag, s, said)
			}
		}
	}
}

// Only the plan message's artifact, for the coach's module, is loaded: one
// in the coach's module's folder, beside it, is never read, nor is the
// league's artifact given for a module no coach plays.
func TestFetchNeverLoadsAnArtifactBesideTheCoachsModule(t *testing.T) {
	m, l, _ := fetchWith(t, fetchCase{tag: "planted", coach: "Bot", plant: true})
	if m.Precompiled || l["artifact"] != "none" {
		t.Fatalf("the coach's bot loaded an artifact beside its module: %v", l)
	}
	m, l, _ = fetchWith(t, fetchCase{tag: "notcoach", coach: "Coach", league: true})
	if m.Precompiled || l["artifact"] != "none" {
		t.Fatalf("a bot not the coach's loaded the coach's artifact: %v", l)
	}
}

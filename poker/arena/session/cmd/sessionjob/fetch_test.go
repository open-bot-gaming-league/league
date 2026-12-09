package main

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"os"
	"path/filepath"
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
	p, b, files := queued(t, 1, 10)
	var msg planMessage
	if err := json.Unmarshal(b, &msg); err != nil {
		t.Fatal(err)
	}
	wasm, err := os.ReadFile(tgenWasm(t))
	if err != nil {
		t.Fatal(err)
	}
	wasm = append(append(bytes.Clone(wasm), 0, byte(1+len(tag)), byte(len(tag))), tag...)
	path := filepath.Join(t.TempDir(), "bot.wasm")
	if err := os.WriteFile(path, wasm, 0o644); err != nil {
		t.Fatal(err)
	}
	e := session.Entrant{Name: "Bot", Module: session.ModuleSHA(wasm), Data: p.Challenger.Data}
	files.local["bots/modules/"+tag] = path
	msg.Modules[e.Module] = "gs://bots/modules/" + tag
	if art {
		a, err := arena.Precompile(wasm)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(native, session.NativeName(wasm)), a, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	var out bytes.Buffer
	c := fetcher{files: files, work: t.TempDir(), native: native, now: time.Now, log: slog.New(slog.NewJSONHandler(&out, nil))}
	mods, err := fetch(context.Background(), c, msg.Modules, msg.Data, []session.Entrant{e}, coach)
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
	return mods["Bot"], line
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

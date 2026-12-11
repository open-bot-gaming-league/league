package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/pubsub"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// Against the emulators (deploy/local/emulators.sh start, then its env),
// the command itself: a queued plan becomes a published result. The first
// execution is killed mid-session, so the plan is never acked; once its
// lease runs out a second execution gets it and plays it through, and its
// hands begin with the very hands the first one published (same seeds,
// same hands). The plan is acked at the end.
func TestEmulatorKilledRunIsPlayedAgain(t *testing.T) {
	gcs := os.Getenv("STORAGE_EMULATOR_HOST")
	if os.Getenv("PUBSUB_EMULATOR_HOST") == "" || gcs == "" {
		t.Skip("no emulators")
	}
	project := os.Getenv("GOOGLE_CLOUD_PROJECT")
	if project == "" {
		project = "demo-obgl"
	}
	bin := filepath.Join(t.TempDir(), "sessionjob")
	// Built as the image builds it, with its source revision stamped in
	// (deploy/cloudrun/Dockerfile): the records name it.
	const revision = "e2e0000000000000000000000000000000000001"
	stamp := "-X github.com/open-bot-gaming-league/league/poker/arena/session.stampedRevision=" + revision
	if out, err := exec.Command("go", "build", "-ldflags", stamp, "-o", bin, ".").CombinedOutput(); err != nil {
		t.Fatalf("build: %v\n%s", err, out)
	}
	ctx := context.Background()
	ps := pubsub.New(project)
	name := fmt.Sprintf("e2e%d", time.Now().UnixNano())
	put := func(base, path string, body any) {
		b, _ := json.Marshal(body)
		req, _ := http.NewRequest("PUT", base+"/v1/"+path, bytes.NewReader(b))
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		rb, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		if resp.StatusCode != 200 {
			t.Fatalf("PUT %s: %d %s", path, resp.StatusCode, rb)
		}
	}
	for _, k := range []string{"plans", "records"} {
		put(ps.Base, ps.Topic(name+k).Path(), map[string]any{})
		put(ps.Base, ps.Subscription(name+k).Path(), map[string]any{"topic": ps.Topic(name + k).Path(), "ackDeadlineSeconds": 10,
			"enableMessageOrdering": k == "records"})
	}

	// The bots' files, in a bucket.
	const hands = 50000 // a table's: enough to take a few seconds
	p, msg, files := queued(t, 2, hands)
	post := func(u string, body []byte) {
		resp, err := http.Post(strings.TrimSuffix(gcs, "/")+u, "application/octet-stream", bytes.NewReader(body))
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != 200 {
			t.Fatalf("POST %s: %d", u, resp.StatusCode)
		}
	}
	bucket := name + "bots" // the emulator's buckets outlive a test run
	msg = bytes.ReplaceAll(msg, []byte(`"gs://bots/`), []byte(`"gs://`+bucket+`/`))
	post("/storage/v1/b?project="+project, []byte(`{"name":"`+bucket+`"}`))
	for obj, local := range files.local {
		name := strings.TrimPrefix(obj, "bots/")
		b, _ := os.ReadFile(local)
		post("/upload/storage/v1/b/"+bucket+"/o?uploadType=media&name="+url.QueryEscape(name), b)
	}
	if err := ps.Topic(name+"plans").Publish(ctx, msg, map[string]string{"session": p.Session, "plan_sha": p.SHA()}, ""); err != nil {
		t.Fatal(err)
	}

	start := func() *exec.Cmd {
		cmd := exec.Command(bin)
		cmd.Env = append(os.Environ(), "GOOGLE_CLOUD_PROJECT="+project, "OBGL_SESSION_PLANS="+name+"plans",
			"OBGL_SESSION_RECORDS="+name+"records", "OBGL_SESSION_LEASE=10", "OBGL_SESSION_WAIT=40s")
		var logs bytes.Buffer
		cmd.Stderr = &logs
		t.Cleanup(func() {
			if t.Failed() {
				t.Logf("sessionjob's log:\n%s", logs.String())
			}
		})
		if err := cmd.Start(); err != nil {
			t.Fatal(err)
		}
		return cmd
	}
	records := ps.Subscription(name + "records")
	var got []pubsub.Received
	take := func(until func() bool, within time.Duration) {
		t.Helper()
		end := time.Now().Add(within)
		for !until() {
			if time.Now().After(end) {
				t.Fatalf("timed out with %d messages", len(got))
			}
			ms, err := records.Pull(ctx, 100)
			if err != nil {
				t.Fatal(err)
			}
			for _, m := range ms {
				records.Ack(ctx, m.AckID)
			}
			got = append(got, ms...)
		}
	}
	count := func(kind string) int {
		n := 0
		for _, m := range got {
			if m.Attributes["kind"] == kind {
				n++
			}
		}
		return n
	}

	first := start()
	take(func() bool { return count("hands") >= 4 }, time.Minute)
	first.Process.Kill()
	if err := first.Wait(); err == nil || count("result") != 0 {
		t.Fatal("the first run finished before it was killed: give it more hands")
	}
	killedAt := len(got)

	second := start()
	done := make(chan error, 1)
	go func() { done <- second.Wait() }()
	take(func() bool { return count("result") == 1 }, 2*time.Minute)
	if err := <-done; err != nil {
		t.Fatalf("the second run: %v", err)
	}

	// Two runs, told apart by their start; the first ended without a result.
	runs := map[string]map[string][]byte{} // started -> table -> its hand lines in chunk order
	for _, m := range got {
		if m.Attributes["kind"] != "hands" {
			continue
		}
		r := runs[m.Attributes["started"]]
		if r == nil {
			r = map[string][]byte{}
			runs[m.Attributes["started"]] = r
		}
		z, err := gzip.NewReader(bytes.NewReader(m.Data))
		if err != nil {
			t.Fatal(err)
		}
		b, _ := io.ReadAll(z)
		r[m.Attributes["table"]] = append(r[m.Attributes["table"]], b...)
	}
	// Pull order is not publish order: find the result by its kind.
	var result pubsub.Received
	for _, m := range got {
		if m.Attributes["kind"] == "result" {
			result = m
		}
	}
	firstRun, secondRun := got[0].Attributes["started"], result.Attributes["started"]
	if len(runs) != 2 || firstRun == secondRun || got[killedAt-1].Attributes["started"] != firstRun {
		t.Fatalf("%d runs", len(runs))
	}
	var res session.SessionResult
	json.Unmarshal(result.Data, &res)
	if res.Hands != 2*hands {
		t.Fatalf("the result counts %d hands", res.Hands)
	}
	if res.Runner != revision {
		t.Fatalf("the result names runner %q, not the job's %q", res.Runner, revision)
	}
	seen := 0
	for _, m := range got {
		var rec struct {
			Runner *string `json:"runner"`
		}
		if m.Attributes["kind"] != "record" {
			continue
		}
		if seen++; json.Unmarshal(m.Data, &rec) != nil || rec.Runner == nil || *rec.Runner != revision {
			t.Fatalf("a table record names runner %v, not %q", rec.Runner, revision)
		}
	}
	if seen == 0 {
		t.Fatal("no table records")
	}
	for table, lines := range runs[firstRun] {
		if again := runs[secondRun][table]; len(lines) == 0 || !bytes.HasPrefix(again, lines) {
			t.Fatalf("table %s: the second run's hands don't begin with the first run's %d bytes", table, len(lines))
		}
	}
	var left struct {
		ReceivedMessages []any `json:"receivedMessages"`
	}
	ps.Call(ctx, "/v1/"+ps.Subscription(name+"plans").Path()+":pull", map[string]any{"maxMessages": 1, "returnImmediately": true}, &left)
	if len(left.ReceivedMessages) != 0 {
		t.Fatal("the plan was not acked")
	}
}

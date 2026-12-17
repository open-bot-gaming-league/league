package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/pubsub"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// Against the emulators (deploy/local/emulators.sh start, then its env),
// the command itself, as a wave's task: a session's run request and
// secret in the run bucket, its bots in another, it plays its two tables
// until the stop marker is written, publishing each table's records and
// hand log signed with the session's secret, and exits 0. Each table's
// last record says it was stopped and names the stamped revision; its
// chunks hold its hands, from hand 1, as many as that record counts.
func TestEmulatorWaveTaskPlaysUntilStopped(t *testing.T) {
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
	topic, sub := ps.Topic(name+"records"), "projects/"+project+"/subscriptions/"+name+"records"
	for _, x := range []struct { // the topic before its subscription
		path string
		body any
	}{{topic.Path(), map[string]any{}}, {sub, map[string]any{"topic": topic.Path(), "ackDeadlineSeconds": 60, "enableMessageOrdering": true}}} {
		path := x.path
		b, _ := json.Marshal(x.body)
		req, _ := http.NewRequest("PUT", ps.Base+"/v1/"+path, bytes.NewReader(b))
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

	// The run bucket and the bots' bucket, as the queue and the league
	// file them (the emulator's buckets outlive a test run: new names).
	_, b, _, _ := filed(t, 0, 2, 2, 0, time.Now())
	runBucket, bots := name+"run", name+"bots"
	post := func(u string, body []byte) {
		t.Helper()
		resp, err := http.Post(strings.TrimSuffix(gcs, "/")+u, "application/octet-stream", bytes.NewReader(body))
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != 200 {
			t.Fatalf("POST %s: %d", u, resp.StatusCode)
		}
	}
	put := func(bucket, obj string, body []byte) {
		post("/upload/storage/v1/b/"+bucket+"/o?uploadType=media&name="+url.QueryEscape(obj), body)
	}
	for _, bk := range []string{runBucket, bots} {
		post("/storage/v1/b?project="+project, []byte(`{"name":"`+bk+`"}`))
	}
	for obj, local := range b.local {
		body, _ := os.ReadFile(local)
		put(bots, strings.TrimPrefix(obj, "bots/"), body)
	}
	for k, v := range b.objects {
		if strings.HasSuffix(k, "request.json") {
			v = bytes.ReplaceAll(v, []byte(`"gs://bots/`), []byte(`"gs://`+bots+`/`))
		}
		put(runBucket, strings.TrimPrefix(k, "run/"), v)
	}
	secret := string(b.objects["run/sessions/sess-1/secret"])

	cmd := exec.Command(bin)
	cmd.Env = append(os.Environ(), "GOOGLE_CLOUD_PROJECT="+project, "OBGL_SESSION_RECORDS="+name+"records",
		"OBGL_SESSION_RUN_BUCKET="+runBucket, "OBGL_SESSION_ID=sess-1", "OBGL_SESSION_FIRST=0", "OBGL_SESSION_TABLES=2",
		"OBGL_SESSION_PER_TASK=2", "OBGL_SESSION_DEADLINE="+strconv.FormatInt(time.Now().Add(3*time.Minute).Unix(), 10),
		"CLOUD_RUN_EXECUTION=e2e-exec")
	var logs bytes.Buffer
	cmd.Stderr = &logs
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	// One Wait, its end a closed channel: whatever ends the test, the task
	// is killed if it still runs and joined before its log is read (the
	// log is written by Wait's copying until then).
	done := make(chan struct{})
	var waited error
	go func() { waited = cmd.Wait(); close(done) }()
	t.Cleanup(func() {
		select {
		case <-done:
		default:
			cmd.Process.Kill()
			<-done
		}
		if t.Failed() {
			t.Logf("sessionjob's log:\n%s", logs.String())
		}
	})

	type message struct {
		attrs map[string]string
		data  []byte
	}
	var got []message
	pull := func() {
		t.Helper()
		var out struct {
			ReceivedMessages []struct {
				AckID   string `json:"ackId"`
				Message struct {
					Data       string            `json:"data"`
					Attributes map[string]string `json:"attributes"`
				} `json:"message"`
			} `json:"receivedMessages"`
		}
		if err := ps.Call(ctx, "/v1/"+sub+":pull", map[string]any{"maxMessages": 100, "returnImmediately": true}, &out); err != nil {
			t.Fatal(err)
		}
		var acks []string
		for _, m := range out.ReceivedMessages {
			data, err := base64.StdEncoding.DecodeString(m.Message.Data)
			if err != nil {
				t.Fatal(err)
			}
			got, acks = append(got, message{m.Message.Attributes, data}), append(acks, m.AckID)
		}
		if len(acks) > 0 {
			if err := ps.Call(ctx, "/v1/"+sub+":acknowledge", map[string]any{"ackIds": acks}, nil); err != nil {
				t.Fatal(err)
			}
		}
	}
	chunks := func(table string) int {
		n := 0
		for _, m := range got {
			if m.attrs["kind"] == "hands" && m.attrs["table"] == table {
				n++
			}
		}
		return n
	}
	end := time.Now().Add(2 * time.Minute)
	for chunks("0") == 0 || chunks("1") == 0 { // both tables are playing: stop them
		if time.Now().After(end) {
			t.Fatalf("no hands from both tables in time: %d messages", len(got))
		}
		pull()
		time.Sleep(100 * time.Millisecond)
	}
	put(runBucket, "sessions/sess-1/stop", nil)
	select {
	case <-done:
		if waited != nil {
			t.Fatalf("the task: %v", waited)
		}
	case <-time.After(time.Minute):
		t.Fatal("the task did not end once stopped") // the cleanup kills and joins it
	}
	for drained := 0; drained < 3; { // what it published before it exited, to the last
		n := len(got)
		pull()
		if len(got) == n {
			drained++
			time.Sleep(200 * time.Millisecond)
		}
	}

	last := map[string]session.TableRecord{}
	hands := map[string][][]byte{} // table -> its chunks' lines, by chunk number
	for _, m := range got {
		attrs := map[string]string{}
		for k, v := range m.attrs {
			if k != "hmac" {
				attrs[k] = v
			}
		}
		if m.attrs["hmac"] != session.Sign([]byte(secret), attrs, m.data) {
			t.Fatalf("a %s message not signed with the session's secret", m.attrs["kind"])
		}
		if m.attrs["session"] != "sess-1" || m.attrs["execution"] != "e2e-exec/0" {
			t.Fatalf("attributes %v", m.attrs)
		}
		switch m.attrs["kind"] {
		case "record":
			var r session.TableRecord
			if err := json.Unmarshal(m.data, &r); err != nil {
				t.Fatal(err)
			}
			if old, ok := last[m.attrs["table"]]; !ok || r.Seq > old.Seq {
				last[m.attrs["table"]] = r
			}
		case "hands":
			seq, _ := strconv.Atoi(m.attrs["seq"])
			z, err := gzip.NewReader(bytes.NewReader(m.data))
			if err != nil {
				t.Fatal(err)
			}
			lines, _ := io.ReadAll(z)
			h := hands[m.attrs["table"]]
			for len(h) <= seq {
				h = append(h, nil)
			}
			h[seq] = lines
			hands[m.attrs["table"]] = h
		default:
			t.Fatalf("a %s message from a wave", m.attrs["kind"])
		}
	}
	for _, table := range []string{"0", "1"} {
		r, ok := last[table]
		if !ok || r.Stop != "stopped" || r.Hands == 0 {
			t.Fatalf("table %s: last record %+v", table, r)
		}
		if r.Runner != revision {
			t.Fatalf("table %s's record names runner %q, not the task's %q", table, r.Runner, revision)
		}
		n := 0
		for c, lines := range hands[table] {
			if lines == nil {
				t.Fatalf("table %s: chunk %d never came", table, c)
			}
			for _, l := range bytes.Split(bytes.TrimSuffix(lines, []byte("\n")), []byte("\n")) {
				var h struct {
					Hand int `json:"hand"`
				}
				if n++; json.Unmarshal(l, &h) != nil || h.Hand != n {
					t.Fatalf("table %s: line %d of its hand log is not hand %d", table, n, n)
				}
			}
		}
		if n != r.Hands {
			t.Fatalf("table %s: %d hands in its chunks, its last record counts %d", table, n, r.Hands)
		}
	}
}

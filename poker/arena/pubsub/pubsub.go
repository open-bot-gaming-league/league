// Package pubsub publishes to Google Cloud Pub/Sub over its REST API with
// only the standard library. With $PUBSUB_EMULATOR_HOST set it talks to
// the emulator there without credentials; otherwise to
// pubsub.googleapis.com with the access token of the machine's service
// account from the metadata server, as on Cloud Run.
package pubsub

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"time"
)

// Token returns an OAuth access token for a request, or "" for none.
type Token func(ctx context.Context) (string, error)

// Client calls one project's Pub/Sub. A try that fails in a way worth
// trying again (no answer within Attempt, a broken connection, 408, 429,
// 5xx) is tried again after each of Backoff's pauses in turn, while the
// call's Budget lasts; the caller's context ending stops it at once. A
// zero Attempt or Budget is no limit.
type Client struct {
	Project string
	Base    string // e.g. https://pubsub.googleapis.com, no trailing slash
	Token   Token  // nil sends no Authorization header
	HTTP    *http.Client
	Backoff []time.Duration
	Attempt time.Duration // one try's limit
	Budget  time.Duration // the whole call's: its tries and pauses together
}

// The defaults New uses: a try may take 20 s, a call a minute, with
// pauses that double from a quarter second.
var (
	DefaultBackoff = []time.Duration{250 * time.Millisecond, 500 * time.Millisecond, time.Second, 2 * time.Second,
		4 * time.Second, 8 * time.Second, 16 * time.Second}
	DefaultAttempt = 20 * time.Second
	DefaultBudget  = time.Minute
)

// New is project's client: the emulator at $PUBSUB_EMULATOR_HOST if that
// is set, else Pub/Sub itself with the metadata server's token.
func New(project string) *Client {
	c := &Client{Project: project, HTTP: &http.Client{}, Backoff: DefaultBackoff, Attempt: DefaultAttempt, Budget: DefaultBudget}
	if h := os.Getenv("PUBSUB_EMULATOR_HOST"); h != "" {
		c.Base = "http://" + h
	} else {
		c.Base, c.Token = "https://pubsub.googleapis.com", MetadataToken(MetadataHost)
	}
	return c
}

// MetadataHost is where a Google Cloud machine asks for its tokens.
const MetadataHost = "http://metadata.google.internal"

// MetadataToken is the default service account's access token from the
// metadata server at host, kept until a minute before it expires. One
// caller at a time asks for a new one; the others wait for it, or for
// their own context to end, whichever is first.
func MetadataToken(host string) Token {
	turn := make(chan struct{}, 1) // held while a token is checked or fetched
	var tok string
	var until time.Time
	hc := &http.Client{Timeout: 10 * time.Second}
	return func(ctx context.Context) (string, error) {
		select {
		case turn <- struct{}{}:
		case <-ctx.Done():
			return "", ctx.Err()
		}
		defer func() { <-turn }()
		if tok != "" && time.Now().Before(until) {
			return tok, nil
		}
		req, err := http.NewRequestWithContext(ctx, "GET", host+"/computeMetadata/v1/instance/service-accounts/default/token", nil)
		if err != nil {
			return "", err
		}
		req.Header.Set("Metadata-Flavor", "Google")
		resp, err := hc.Do(req)
		if err != nil {
			return "", fmt.Errorf("pubsub: the metadata server: %w", err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			b, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
			return "", fmt.Errorf("pubsub: the metadata server says %s: %s", resp.Status, b)
		}
		var t struct {
			AccessToken string `json:"access_token"`
			ExpiresIn   int    `json:"expires_in"`
		}
		if err := json.NewDecoder(resp.Body).Decode(&t); err != nil || t.AccessToken == "" {
			return "", fmt.Errorf("pubsub: no token from the metadata server (%v)", err)
		}
		tok, until = t.AccessToken, time.Now().Add(time.Duration(t.ExpiresIn)*time.Second-time.Minute)
		return tok, nil
	}
}

// Error is an answer from Pub/Sub other than 200.
type Error struct {
	Status int
	Body   string
}

func (e *Error) Error() string { return fmt.Sprintf("pubsub: %d %s", e.Status, e.Body) }

// retryable is whether a try that failed with err, while the call's
// context still had time, may succeed if made again: an answer that says
// so, or no answer at all (a broken connection, a try's time running out).
func retryable(err error) bool {
	var e *Error
	if errors.As(err, &e) {
		return e.Status == 408 || e.Status == 429 || e.Status >= 500
	}
	return true
}

// within is ctx limited to d from now, or ctx itself if d is zero.
func within(ctx context.Context, d time.Duration) (context.Context, context.CancelFunc) {
	if d <= 0 {
		return context.WithCancel(ctx)
	}
	return context.WithTimeout(ctx, d)
}

// Call POSTs in as JSON to path (from /v1/) and decodes the answer into
// out, if out is not nil, trying again as the Client says.
func (c *Client) Call(ctx context.Context, path string, in, out any) error {
	body, err := json.Marshal(in)
	if err != nil {
		return err
	}
	call, cancel := within(ctx, c.Budget)
	defer cancel()
	for i := 0; ; i++ {
		try, stop := within(call, c.Attempt)
		err = c.once(try, path, body, out)
		stop()
		switch {
		case err == nil:
			return nil
		case ctx.Err() != nil:
			return fmt.Errorf("%w (after %v)", ctx.Err(), err)
		case call.Err() != nil:
			return fmt.Errorf("pubsub: no success in %v, %d tries: %w", c.Budget, i+1, err)
		case i >= len(c.Backoff) || !retryable(err):
			return err
		}
		select {
		case <-call.Done():
			if ctx.Err() != nil {
				return fmt.Errorf("%w (after %v)", ctx.Err(), err)
			}
			return fmt.Errorf("pubsub: no success in %v, %d tries: %w", c.Budget, i+1, err)
		case <-time.After(c.Backoff[i]):
		}
	}
}

func (c *Client) once(ctx context.Context, path string, body []byte, out any) error {
	req, err := http.NewRequestWithContext(ctx, "POST", c.Base+path, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	if c.Token != nil {
		tok, err := c.Token(ctx)
		if err != nil {
			return err
		}
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	resp, err := c.HTTP.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if err != nil {
		return err
	}
	if resp.StatusCode != http.StatusOK {
		if len(b) > 512 {
			b = b[:512]
		}
		return &Error{Status: resp.StatusCode, Body: string(bytes.TrimSpace(b))}
	}
	if out == nil {
		return nil
	}
	if err := json.Unmarshal(b, out); err != nil {
		return fmt.Errorf("pubsub: %s answered %q: %w", path, b, err)
	}
	return nil
}

// Topic is one of the client's project's topics, by its short name.
type Topic struct {
	c    *Client
	name string
}

func (c *Client) Topic(name string) *Topic { return &Topic{c: c, name: name} }

// Path is the topic's full name, projects/<p>/topics/<name>.
func (t *Topic) Path() string {
	return "projects/" + url.PathEscape(t.c.Project) + "/topics/" + url.PathEscape(t.name)
}

// Publish publishes one message and returns when Pub/Sub has it. A retry
// after an answer that was lost can publish it twice: subscribers must
// take a message they already have as a no-op.
func (t *Topic) Publish(ctx context.Context, data []byte, attrs map[string]string, orderingKey string) error {
	type msg struct {
		Data        string            `json:"data"`
		Attributes  map[string]string `json:"attributes,omitempty"`
		OrderingKey string            `json:"orderingKey,omitempty"`
	}
	in := struct {
		Messages []msg `json:"messages"`
	}{[]msg{{base64.StdEncoding.EncodeToString(data), attrs, orderingKey}}}
	var out struct {
		MessageIDs []string `json:"messageIds"`
	}
	if err := t.c.Call(ctx, "/v1/"+t.Path()+":publish", in, &out); err != nil {
		return fmt.Errorf("pubsub: publish to %s: %w", t.name, err)
	}
	if len(out.MessageIDs) != 1 {
		return fmt.Errorf("pubsub: publish to %s: %d message ids for one message", t.name, len(out.MessageIDs))
	}
	return nil
}

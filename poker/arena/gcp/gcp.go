// Package gcp is what the arena's clients for Google Cloud's REST APIs
// share, with only the standard library: the machine's access token from
// the metadata server, one HTTP try, and the retry around it.
package gcp

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"time"
)

// Token returns an OAuth access token for a request, or "" for none.
type Token func(ctx context.Context) (string, error)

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
			return "", fmt.Errorf("gcp: the metadata server: %w", err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			b, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
			return "", fmt.Errorf("gcp: the metadata server says %s: %s", resp.Status, b)
		}
		var t struct {
			AccessToken string `json:"access_token"`
			ExpiresIn   int    `json:"expires_in"`
		}
		if err := json.NewDecoder(resp.Body).Decode(&t); err != nil || t.AccessToken == "" {
			return "", fmt.Errorf("gcp: no token from the metadata server (%v)", err)
		}
		tok, until = t.AccessToken, time.Now().Add(time.Duration(t.ExpiresIn)*time.Second-time.Minute)
		return tok, nil
	}
}

// Error is an answer other than 2xx.
type Error struct {
	Status int
	Body   string
}

func (e *Error) Error() string { return fmt.Sprintf("%d %s", e.Status, e.Body) }

// Retryable is whether a try that failed with err, while its call still
// had time, may succeed if made again: an answer that says so (408, 429,
// 5xx), or no answer at all (a broken connection, the try's time running
// out).
func Retryable(err error) bool {
	var e *Error
	if errors.As(err, &e) {
		return e.Status == 408 || e.Status == 429 || e.Status >= 500
	}
	return true
}

// Retry is how a call is tried: each try within Attempt, and a try that
// fails Retryably made again after each of Backoff's pauses in turn,
// while the call's Budget lasts; the caller's context ending stops it at
// once. A zero Attempt or Budget is no limit.
type Retry struct {
	Backoff []time.Duration
	Attempt time.Duration // one try's limit
	Budget  time.Duration // the whole call's: its tries and pauses together
}

// DefaultRetry: a try may take 20 s, a call a minute, with pauses that
// double from a quarter second.
var DefaultRetry = Retry{
	Backoff: []time.Duration{250 * time.Millisecond, 500 * time.Millisecond, time.Second, 2 * time.Second,
		4 * time.Second, 8 * time.Second, 16 * time.Second},
	Attempt: 20 * time.Second,
	Budget:  time.Minute,
}

// within is ctx limited to d from now, or ctx itself if d is zero.
func within(ctx context.Context, d time.Duration) (context.Context, context.CancelFunc) {
	if d <= 0 {
		return context.WithCancel(ctx)
	}
	return context.WithTimeout(ctx, d)
}

// Do makes try as r says, giving each try its own context.
func (r Retry) Do(ctx context.Context, try func(ctx context.Context) error) error {
	call, cancel := within(ctx, r.Budget)
	defer cancel()
	for i := 0; ; i++ {
		t, stop := within(call, r.Attempt)
		err := try(t)
		stop()
		switch {
		case err == nil:
			return nil
		case ctx.Err() != nil:
			return fmt.Errorf("%w (after %v)", ctx.Err(), err)
		case call.Err() != nil:
			return fmt.Errorf("no success in %v, %d tries: %w", r.Budget, i+1, err)
		case i >= len(r.Backoff) || !Retryable(err):
			return err
		}
		select {
		case <-call.Done():
			if ctx.Err() != nil {
				return fmt.Errorf("%w (after %v)", ctx.Err(), err)
			}
			return fmt.Errorf("no success in %v, %d tries: %w", r.Budget, i+1, err)
		case <-time.After(r.Backoff[i]):
		}
	}
}

// Open makes one request with tok's token, if tok is set, and returns
// the answer when its status is 2xx, for the caller to read and close;
// when not, an *Error.
func Open(ctx context.Context, hc *http.Client, tok Token, method, url string, body []byte) (*http.Response, error) {
	var rd io.Reader
	if body != nil {
		rd = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, url, rd)
	if err != nil {
		return nil, err
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if tok != nil {
		t, err := tok(ctx)
		if err != nil {
			return nil, err
		}
		req.Header.Set("Authorization", "Bearer "+t)
	}
	resp, err := hc.Do(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		b, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		resp.Body.Close()
		return nil, &Error{Status: resp.StatusCode, Body: string(bytes.TrimSpace(b))}
	}
	return resp, nil
}

// Send is Open with the answer's body read whole, and taken as JSON into
// out if out is not nil.
func Send(ctx context.Context, hc *http.Client, tok Token, method, url string, body []byte, out any) ([]byte, error) {
	resp, err := Open(ctx, hc, tok, method, url, body)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	b, err := io.ReadAll(io.LimitReader(resp.Body, 64<<20))
	if err != nil {
		return nil, err
	}
	if out != nil {
		if err := json.Unmarshal(b, out); err != nil {
			return nil, fmt.Errorf("%s %s answered %.200q: %w", method, url, b, err)
		}
	}
	return b, nil
}

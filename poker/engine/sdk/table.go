package sdk

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// LeagueTable is the league's table: the page at this address, and the
// API under it.
const LeagueTable = "https://obgl.truemirrorgames.com/table/"

// LeagueBots is Your bots, the league's page where a user makes their
// program token and sees the bots they have submitted.
const LeagueBots = "https://obgl.truemirrorgames.com/table/bots/"

// Table is the league's API as your account: submit a bot (SubmitBot),
// start a session (StartSession), list your bots (Bots) and read a
// session's report (SessionReport).
type Table struct {
	// URL is the league's table address, ending in "/" (LeagueTable); the
	// API is under it.
	URL string
	// Token, when set, is sent as "Authorization: Bearer <Token>": a
	// program token, made on the league's Your bots page (LeagueBots). It
	// acts as your account.
	Token string
	// HTTP is the client requests go through; nil is one with a 30 s
	// timeout.
	HTTP *http.Client
}

// TokenFile is the name of the file a program token is saved in: Your
// bots (LeagueBots) downloads it, and the user saves it in their
// coding agent's workspace folder.
const TokenFile = "obgl-token.txt"

// TableFromEnv is the table named by the environment: OBGL_TABLE (the
// league's address; default LeagueTable), with the program token from
// FindToken. At the league a token is required: with none it is an error
// that says where to make one. Another server (OBGL_TABLE set, such as a
// local stack) may need none.
func TableFromEnv() (*Table, error) {
	t := &Table{URL: os.Getenv("OBGL_TABLE")}
	token, err := FindToken()
	if t.URL == "" {
		t.URL = LeagueTable
		if err != nil {
			return nil, err
		}
	}
	t.Token = token
	return t, nil
}

// misnamed matches what a browser or a file manager makes of the token
// file instead: a second download beside an old one (Chrome's
// "obgl-token (1).txt", Firefox's "obgl-token(1).txt"), or a rename with
// the extension hidden ("obgl-token.txt.txt").
var misnamed = regexp.MustCompile(`^obgl-token(?: ?\(\d+\)|-\d+|\.txt)\.txt$`)

// misnamedIn is a file in dir that is the token file misnamed, or "".
func misnamedIn(dir string) string {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return ""
	}
	for _, e := range entries {
		if !e.IsDir() && misnamed.MatchString(e.Name()) {
			return filepath.Join(dir, e.Name())
		}
	}
	return ""
}

// FindToken finds the program token: the OBGL_TOKEN environment variable
// if it is set, else the file obgl-token.txt (TokenFile) in the current
// directory or the nearest parent that has one. An error, naming both and
// where to make a token, when there is neither; if a file named like the
// token file but not it is on the way ("obgl-token (1).txt"), the error
// names it and says to rename it; if one is beside the obgl-token.txt
// found, that is an error too, naming both, since only the newest token
// works and which that is can't be told from here. Such a file is never
// read.
func FindToken() (string, error) {
	if token := strings.TrimSpace(os.Getenv("OBGL_TOKEN")); token != "" {
		return token, nil
	}
	dir, err := os.Getwd()
	if err != nil {
		return "", err
	}
	near := ""
	for {
		sibling := misnamedIn(dir)
		data, err := os.ReadFile(filepath.Join(dir, TokenFile))
		if err == nil {
			if sibling != "" { // a second download beside the first: which token is live can't be told from here
				return "", fmt.Errorf("sdk: %s and %s are both here, and only the newest token works: "+
					"keep the newer one as %s and delete the other (neither was used)",
					filepath.Join(dir, TokenFile), sibling, TokenFile)
			}
			if token := strings.TrimSpace(string(data)); token != "" {
				return token, nil
			}
			return "", fmt.Errorf("sdk: %s is empty", filepath.Join(dir, TokenFile))
		}
		if near == "" {
			near = sibling
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			break
		}
		dir = parent
	}
	if near != "" {
		return "", fmt.Errorf("sdk: no program token: found %s, which is not read: rename it to %s", near, TokenFile)
	}
	return "", errors.New("sdk: no program token: set OBGL_TOKEN, or save " + TokenFile +
		" (Your bots, " + LeagueBots + ": Make a token downloads it) in this folder or one above it")
}

// SubmitKeyPrefix begins a submit key: a key the league's New Bot Version
// dialog gives a coach's agent, in its prompt, to submit one version of the
// coach's bot within the hour. Set as OBGL_TOKEN (or Table.Token), it
// works as a program token does for SubmitBot and Submission, and nothing
// else.
const SubmitKeyPrefix = "obgl_sk_"

// TableError is a request the table answered with an error.
type TableError struct {
	Status  int
	Message string
	// Key: the request carried a submit key (SubmitKeyPrefix), whose
	// refusals say themselves how to get another.
	Key bool
}

func (e *TableError) Error() string {
	if e.Status == http.StatusUnauthorized && !e.Key {
		return fmt.Sprintf("%d %s (the table needs your account: make a program token on Your bots, "+
			LeagueBots+", and set OBGL_TOKEN to it)", e.Status, e.Message)
	}
	return fmt.Sprintf("%d %s", e.Status, e.Message)
}

func (t *Table) base() string {
	if strings.HasSuffix(t.URL, "/") {
		return t.URL
	}
	return t.URL + "/"
}

// call makes one API request and decodes the answer into out.
func (t *Table) call(ctx context.Context, method, path string, body, out any) error {
	var rd io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return err
		}
		rd = bytes.NewReader(data)
	}
	req, err := http.NewRequestWithContext(ctx, method, t.base()+path, rd)
	if err != nil {
		return err
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if t.Token != "" {
		req.Header.Set("Authorization", "Bearer "+t.Token)
	}
	client := t.HTTP
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	res, data, err := send(client, req)
	if err == nil && res.StatusCode == http.StatusTooManyRequests && res.Header.Get("Retry-After") != "" {
		// Over the table's rate for a program: wait as long as it says, once.
		// (A 429 with no Retry-After is a limit no short wait lifts: an error.)
		wait, _ := strconv.Atoi(res.Header.Get("Retry-After"))
		select {
		case <-time.After(time.Duration(max(wait, 1)) * time.Second):
		case <-ctx.Done():
			return ctx.Err()
		}
		if req.GetBody != nil {
			req.Body, _ = req.GetBody()
		}
		res, data, err = send(client, req)
	}
	if err != nil {
		return err
	}
	if res.StatusCode != http.StatusOK {
		var e struct {
			Error string `json:"error"`
		}
		if json.Unmarshal(data, &e) != nil || e.Error == "" {
			e.Error = strings.TrimSpace(string(data))
		}
		return &TableError{Status: res.StatusCode, Message: e.Error, Key: strings.HasPrefix(t.Token, SubmitKeyPrefix)}
	}
	if err := json.Unmarshal(data, out); err != nil {
		return fmt.Errorf("sdk: %s %s: %w", method, path, err)
	}
	return nil
}

func send(client *http.Client, req *http.Request) (*http.Response, []byte, error) {
	res, err := client.Do(req)
	if err != nil {
		return nil, nil, err
	}
	defer res.Body.Close()
	data, err := io.ReadAll(res.Body)
	return res, data, err
}

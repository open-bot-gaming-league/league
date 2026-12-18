package sdk

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"
)

// A submitted bot is one WebAssembly module and, optionally, a directory
// of data files it reads at run time (less than 1 GiB: a seat holds its
// memory and its data together, 1 GiB). The league keeps each
// submission as a numbered version of a named bot of your account's.
// SubmitBot does the whole of it; go run ./sdk/cmd/bot submit is the
// command for it.

// BotVersion is one version of one of your submitted bots.
type BotVersion struct {
	Name string `json:"name"`
	// Semver is the version's number as submitted ("1.0.3"): what the
	// league shows it by. "" for one submitted before versions had them.
	Semver string `json:"semver"`
	// Version is the league's own count of the name's versions.
	Version    int      `json:"version"`
	Submission string   `json:"submission"`
	CreatedAt  int64    `json:"created_at"` // unix seconds
	Wasm       FileHash `json:"wasm"`
	DataFiles  int      `json:"data_files"`
	DataBytes  int64    `json:"data_bytes"`
	Division   string   `json:"division"` // one of Divisions
}

// Divisions are the divisions a version can be submitted to, fixed once it is:
//
//   - beginner: it plays the five beginner fish.
//   - league: it plays bots other coaches have entered in League, with
//     beginner fish in the seats until enough other coaches have League
//     bots, and for 7 days after the league accepts it, it also defends
//     in other coaches' sessions if it is a six-seat build. One bot per
//     coach at any session table. A League entry can't be withdrawn.
//
// To choose differently, submit again: the same files are not uploaded
// twice. (A version submitted to practice, before it closed, is listed as
// a Practice Bot and plays no more sessions.)
var Divisions = []string{"beginner", "league"}

// semverRe is a version's number as the league takes it (bots.py's SEMVER).
var semverRe = regexp.MustCompile(`^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$`)

// Sizes are the hands a session can aim for, each with its price in
// credits: 10,000 for 100, 100,000 for 900. Every submission of a
// six-seat bot plays one, and pays for it; so does StartSession.
var Sizes = map[int]int{10000: 100, 100000: 900}

// Label is what a version's division is called: "Beginner", "Practice Bot"
// or "League Bot". A version the league kept before divisions is a Beginner one.
func (v BotVersion) Label() string {
	switch v.Division {
	case "practice":
		return "Practice Bot"
	case "league":
		return "League Bot"
	}
	return "Beginner"
}

// Named is the version as a coach knows it: "mybot 1.0.3", or "mybot v2"
// (the league's number) for one submitted before versions had semvers.
func (v BotVersion) Named() string {
	if v.Semver != "" {
		return v.Name + " " + v.Semver
	}
	return fmt.Sprintf("%s v%d", v.Name, v.Version)
}

// String is the version on one line: "mybot 1.0.3  2026-11-27 03:10 UTC
// wasm 5.1 MB 54917f724b73  data 1 file 1.07 GB  League Bot".
func (v BotVersion) String() string {
	sha := v.Wasm.SHA256
	if len(sha) > 12 {
		sha = sha[:12]
	}
	return fmt.Sprintf("%s  %s  wasm %s %s  data %s %s  %s", v.Named(),
		time.Unix(v.CreatedAt, 0).UTC().Format("2006-01-02 15:04 UTC"), Bytes(v.Wasm.Size), sha, files(v.DataFiles), Bytes(v.DataBytes),
		v.Label())
}

// submitBody is a submission's request: its name, semver, division and files.
func submitBody(opt SubmitOptions, wasm FileHash, data []dataFile) map[string]any {
	body := map[string]any{"name": opt.Name, "semver": opt.Semver, "division": opt.Division, "wasm": wasm, "data": data}
	if opt.Size != 0 {
		body["size"] = opt.Size
	}
	return body
}

// FileHash is a file as the league knows it: its size and sha256.
type FileHash struct {
	Size   int64  `json:"size"`
	SHA256 string `json:"sha256"`
}

// SubmitOptions is what SubmitBot submits.
type SubmitOptions struct {
	Name string // the bot's name: lowercase letters, digits and '-'
	// Semver is the version's number, MAJOR.MINOR.PATCH ("1.0.3"; each
	// 0-999999, no leading zeros). A name's semver names one set of
	// files: the league refuses it with other files. The same files
	// submitted again keep the semver they were first given.
	Semver  string
	Wasm    string // the module's file
	DataDir string // the data directory; "" for none
	// Division is the division the version is submitted to, and keeps:
	// one of Divisions (required).
	Division string
	// Size is the hands the version's session aims for: 0 (the league's
	// default, 10000) or one of Sizes. A six-seat version plays a session
	// as it is accepted, and the submission is charged its price.
	Size int
	// Log, if not nil, is told each step in one plain line.
	Log func(string)
	// Upload is the client the files go through (to the upload URLs the
	// league gives, which carry their own permission: no token is sent);
	// nil is one with a 10 minute timeout a request.
	Upload *http.Client
}

// UploadChunk is the most SubmitBot sends in one request: a multiple of
// 256 KiB, as Cloud Storage's resumable uploads require.
const UploadChunk = 8 << 20

// retryWait is how long to wait before the nth retry of an upload.
var retryWait = func(n int) time.Duration { return time.Duration(1<<n) * time.Second }

// checkWait is how long to wait before the nth look at a submission
// being checked.
var checkWait = func(n int) time.Duration { return min(time.Duration(n+1), 5) * time.Second }

// Submission is a submission as the league has it.
type Submission struct {
	ID          string      `json:"id"`
	Name        string      `json:"name"`
	State       string      `json:"state"`        // open, checking, then finalized or rejected
	RequestedAt int64       `json:"requested_at"` // when it was finalized (asked to be checked), unix seconds
	Problems    []string    `json:"problems"`     // rejected: why
	Bot         *BotVersion `json:"bot"`          // finalized: the version
	SessionID   string      `json:"session_id"`   // finalized, a six-seat bot: the session filed with it (its report: how it went)
	SessionURL  string      `json:"session_url"`  // its page, from the league's root
	Note        string      `json:"note"`         // finalized: anything the coach should know about it
}

// CheckFor is how long SubmitBot waits for the league's check before it
// returns, leaving the check to go on (Table.Submission says where it stands).
var CheckFor = 15 * time.Minute

// Submission is one of your submissions, now.
func (t *Table) Submission(ctx context.Context, id string) (Submission, error) {
	var s Submission
	err := t.call(ctx, "GET", "api/bots/submissions/"+id, nil, &s)
	return s, err
}

// submission is the league's answer about a submission, with its uploads.
type submission struct {
	Submission
	Uploads []struct {
		SHA256  string `json:"sha256"`
		Size    int64  `json:"size"`
		Done    bool   `json:"done"`
		Session string `json:"session"` // where to upload it, if not done
	} `json:"uploads"`
}

type dataFile struct {
	Path string `json:"path"`
	FileHash
	local string
}

// SubmitBot submits a bot: it hashes the files, declares them, uploads
// each one the league does not already have for your account (so a new
// version with the same data sends only its module), and asks the league
// to check and keep it, and waits for its answer: the version, or why it
// was refused. Run it again after a failure: a submission of the same
// files picks up where the last one stopped (or, if the league is checking
// it, waits for that).
func (t *Table) SubmitBot(ctx context.Context, opt SubmitOptions) (BotVersion, error) {
	say := opt.Log
	if say == nil {
		say = func(string) {}
	}
	if !semverRe.MatchString(opt.Semver) {
		// Before hashing what may be gigabytes: the league would refuse it.
		return BotVersion{}, fmt.Errorf("sdk: version %q: MAJOR.MINOR.PATCH, e.g. 1.0.3 (each 0-999999, no leading zeros)", opt.Semver)
	}
	if !slices.Contains(Divisions, opt.Division) {
		return BotVersion{}, fmt.Errorf("sdk: division %q: %s", opt.Division, strings.Join(Divisions, ", "))
	}
	if _, ok := Sizes[opt.Size]; opt.Size != 0 && !ok {
		return BotVersion{}, fmt.Errorf("sdk: size %d: 10000 or 100000 hands", opt.Size)
	}
	wasm, err := os.Stat(opt.Wasm)
	if err != nil {
		return BotVersion{}, err
	}
	if !wasm.Mode().IsRegular() {
		return BotVersion{}, fmt.Errorf("sdk: %s is not a file", opt.Wasm)
	}
	var data []dataFile
	if opt.DataDir != "" {
		if data, err = listData(opt.DataDir); err != nil {
			return BotVersion{}, err
		}
	}
	var dataBytes int64
	for _, f := range data {
		dataBytes += f.Size
	}
	say(fmt.Sprintf("bot %s: wasm %s %s; data %s %s", opt.Name, opt.Wasm, Bytes(wasm.Size()), files(len(data)), Bytes(dataBytes)))

	start := time.Now()
	wasmHash, err := hashFile(opt.Wasm)
	if err != nil {
		return BotVersion{}, err
	}
	local := map[string]string{wasmHash.SHA256: opt.Wasm}
	for i := range data {
		if data[i].FileHash, err = hashFile(data[i].local); err != nil {
			return BotVersion{}, err
		}
		local[data[i].SHA256] = data[i].local
	}
	say(fmt.Sprintf("hashed %s in %.1f s", Bytes(wasm.Size()+dataBytes), time.Since(start).Seconds()))

	api := *t
	if api.HTTP == nil {
		api.HTTP = &http.Client{Timeout: 2 * time.Minute}
	}
	if data == nil {
		data = []dataFile{}
	}
	var sub submission
	if err := api.call(ctx, "POST", "api/bots/submissions", submitBody(opt, wasmHash, data), &sub); err != nil {
		return BotVersion{}, err
	}
	if sub.State == "checking" {
		say(fmt.Sprintf("submission %s: uploaded before; the league is checking it", sub.ID))
		return answer(ctx, &api, sub, say)
	}
	var todo, sending int64
	for _, u := range sub.Uploads {
		if !u.Done {
			todo++
			sending += u.Size
		}
	}
	say(fmt.Sprintf("submission %s: %s to upload, %s", sub.ID, files(int(todo)), Bytes(sending)))

	up := opt.Upload
	if up == nil {
		up = &http.Client{Timeout: 10 * time.Minute}
	}
	for _, u := range sub.Uploads {
		if u.Done {
			continue
		}
		if u.Session == "" {
			return BotVersion{}, fmt.Errorf("sdk: the league gave no upload session for %s", local[u.SHA256])
		}
		begun := time.Now()
		say(fmt.Sprintf("upload %s %s", local[u.SHA256], Bytes(u.Size)))
		if err := uploadFile(ctx, up, u.Session, local[u.SHA256], u.Size, say); err != nil {
			return BotVersion{}, fmt.Errorf("sdk: uploading %s: %w (run the same submit again to resume)", local[u.SHA256], err)
		}
		secs := time.Since(begun).Seconds()
		say(fmt.Sprintf("uploaded %s in %.1f s (%s/s)", local[u.SHA256], secs, Bytes(int64(float64(u.Size)/max(secs, 1e-3)))))
	}

	if err := api.call(ctx, "POST", "api/bots/submissions/"+sub.ID+"/finalize", nil, &sub); err != nil {
		return BotVersion{}, err
	}
	return answer(ctx, &api, sub, say)
}

// answer waits while the league checks a submission (it reads every file
// back and checks the module): the version it files, or why it refused.
func answer(ctx context.Context, api *Table, sub submission, say func(string)) (BotVersion, error) {
	// sub's uploads are not looked at again: only its Submission is renewed.
	begun := time.Now()
	if sub.State == "checking" {
		say("checking: the league reads every file back and checks the module")
	}
	next := 30 * time.Second
	for n := 0; sub.State == "checking"; n++ {
		if time.Since(begun) >= CheckFor {
			return BotVersion{}, fmt.Errorf("Still checking. See where it stands with: go run ./sdk/cmd/bot status %s", sub.ID)
		}
		select {
		case <-time.After(checkWait(n)):
		case <-ctx.Done():
			return BotVersion{}, ctx.Err()
		}
		s, err := api.Submission(ctx, sub.ID)
		if err != nil {
			return BotVersion{}, err
		}
		sub.Submission = s
		if since := time.Since(begun); sub.State == "checking" && since >= next {
			say(fmt.Sprintf("  still checking (%.0f s)", since.Seconds()))
			next += 30 * time.Second
		}
	}
	switch {
	case sub.State == "rejected":
		return BotVersion{}, fmt.Errorf("the league refused the submission: %s", strings.Join(sub.Problems, "; "))
	case sub.State != "finalized" || sub.Bot == nil:
		return BotVersion{}, fmt.Errorf("sdk: submission %s is %s", sub.ID, sub.State)
	}
	say(fmt.Sprintf("accepted in %.1f s", time.Since(begun).Seconds()))
	if sub.Note != "" {
		say(sub.Note)
	}
	if sub.SessionID != "" {
		// The id says which session was filed with the version, not how it
		// stands now: its start can fail after this, and its price be refunded.
		say(fmt.Sprintf("session %s, filed with this version; its report says how it went and what it cost: %s", sub.SessionID, api.page(sub.SessionURL)))
	}
	return *sub.Bot, nil
}

// SessionOptions is what StartSession starts.
type SessionOptions struct {
	Bot string // the bot's name
	// Division is the version's division: one of Divisions (required).
	// The same files submitted to two divisions are two versions with
	// one semver; this says which plays.
	Division string
	// Version is its semver ("1.0.3"); "" with Number 0: its highest in
	// Division.
	Version string
	// Number is the league's own number of a version submitted before
	// versions had semvers (BotVersion.Version); 0: Version says.
	Number int
	Size   int // the hands the session aims for: 0 (10000) or one of Sizes
}

// SessionStart is a session the league queued.
type SessionStart struct {
	Session string `json:"session"`
	State   string `json:"state"`
	Tables  int    `json:"tables"`
	URL     string `json:"url"` // its report's page
}

// StartSession plays a version you submitted before in another session,
// and pays for it: what SubmitBot does when it files a version, with no
// upload. The version keeps its division. It sends a request key made for
// this call, so the league files one session for it however often the
// request reaches it.
func (t *Table) StartSession(ctx context.Context, opt SessionOptions) (SessionStart, error) {
	if _, ok := Sizes[opt.Size]; opt.Size != 0 && !ok {
		return SessionStart{}, fmt.Errorf("sdk: size %d: 10000 or 100000 hands", opt.Size)
	}
	key := make([]byte, 16)
	if _, err := rand.Read(key); err != nil {
		return SessionStart{}, err
	}
	body := map[string]any{"bot": opt.Bot, "request": hex.EncodeToString(key)}
	if !slices.Contains(Divisions, opt.Division) {
		return SessionStart{}, fmt.Errorf("sdk: division %q: %s", opt.Division, strings.Join(Divisions, ", "))
	}
	body["division"] = opt.Division
	switch {
	case opt.Version != "" && opt.Number != 0:
		return SessionStart{}, fmt.Errorf("sdk: a version's semver or its number, not both")
	case opt.Version != "":
		if !semverRe.MatchString(opt.Version) {
			return SessionStart{}, fmt.Errorf("sdk: version %q: MAJOR.MINOR.PATCH, e.g. 1.0.3", opt.Version)
		}
		body["version"] = opt.Version
	case opt.Number != 0:
		body["version"] = opt.Number
	}
	if opt.Size != 0 {
		body["size"] = opt.Size
	}
	var s SessionStart
	if err := t.call(ctx, "POST", "api/bots/sessions", body, &s); err != nil {
		return SessionStart{}, err
	}
	s.URL = t.page(s.URL)
	return s, nil
}

// page is a path the league gave ("/table/sessions/s-..."), as an address
// from the table's URL; as given, if either does not parse.
func (t *Table) page(path string) string {
	base, err := url.Parse(t.base())
	if err != nil {
		return path
	}
	p, err := url.Parse(path)
	if err != nil {
		return path
	}
	return base.ResolveReference(p).String()
}

// Bots lists your account's submitted bots, every version, by name.
func (t *Table) Bots(ctx context.Context) ([]BotVersion, error) {
	var out struct {
		Bots []BotVersion `json:"bots"`
	}
	err := t.call(ctx, "GET", "api/bots", nil, &out)
	return out.Bots, err
}

// listData is every file under dir, by its path from dir with '/'
// between parts, sorted. Only regular files: a link, or a name the league
// refuses (hidden: starting with '.'), is an error naming it.
func listData(dir string) ([]dataFile, error) {
	var out []dataFile
	err := filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if p == dir {
			return nil
		}
		rel, err := filepath.Rel(dir, p)
		if err != nil {
			return err
		}
		rel = filepath.ToSlash(rel)
		if strings.HasPrefix(d.Name(), ".") {
			return fmt.Errorf("sdk: %s: the league does not take hidden files or folders in a bot's data; remove or rename it", rel)
		}
		if d.IsDir() {
			return nil
		}
		if !d.Type().IsRegular() {
			return fmt.Errorf("sdk: %s is not a regular file (a link?); put the file itself in the data folder", rel)
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		out = append(out, dataFile{Path: rel, FileHash: FileHash{Size: info.Size()}, local: p})
		return nil
	})
	sort.Slice(out, func(i, j int) bool { return out[i].Path < out[j].Path })
	return out, err
}

func hashFile(path string) (FileHash, error) {
	f, err := os.Open(path)
	if err != nil {
		return FileHash{}, err
	}
	defer f.Close()
	h := sha256.New()
	n, err := io.Copy(h, f)
	if err != nil {
		return FileHash{}, err
	}
	return FileHash{Size: n, SHA256: hex.EncodeToString(h.Sum(nil))}, nil
}

// uploadFile sends the file at path, size bytes, to an upload session by
// Cloud Storage's resumable upload protocol: it asks the session how much
// it has (a run before this one may have sent some), then PUTs the rest
// UploadChunk bytes at a time. After a failed PUT it asks again and goes
// on from there, a few times before giving up.
func uploadFile(ctx context.Context, client *http.Client, session, path string, size int64, say func(string)) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()

	var have int64
	failures, next, query, first := 0, size/10, true, true
	for {
		n := int64(0) // a status query: how much the session has
		if !query && have < size {
			n = min(int64(UploadChunk), size-have)
		}
		res, body, err := putChunk(ctx, client, session, f, have, n, size)
		query = false
		if err == nil {
			switch {
			case res.StatusCode == http.StatusOK || res.StatusCode == http.StatusCreated:
				return nil
			case res.StatusCode == http.StatusPermanentRedirect:
				if have, err = rangeEnd(res.Header.Get("Range")); err != nil {
					return err
				}
				if have == size {
					return errors.New("the upload session has every byte but did not finish the file")
				}
				failures = 0
				if first && have > 0 {
					say(fmt.Sprintf("  resuming at %s", Bytes(have)))
				}
				first = false
				if size >= 100*UploadChunk && have >= next {
					say(fmt.Sprintf("  %d%% %s", 100*have/size, Bytes(have)))
					next = have + size/10
				}
				continue
			case res.StatusCode < 500 && res.StatusCode != http.StatusTooManyRequests:
				return uploadError(res, body)
			}
		}
		if failures++; failures > 5 {
			if err != nil {
				return err
			}
			return uploadError(res, body)
		}
		why := ""
		if err != nil {
			why = err.Error()
		} else {
			why = res.Status
		}
		say(fmt.Sprintf("  retry %d after: %s", failures, why))
		select {
		case <-time.After(retryWait(failures)):
		case <-ctx.Done():
			return ctx.Err()
		}
		query = true // the session may have kept part of the chunk: ask before sending more
	}
}

// putChunk PUTs n bytes of f from offset `from`; n == 0 is a status query
// ("bytes */size").
func putChunk(ctx context.Context, client *http.Client, session string, f *os.File, from, n, size int64) (*http.Response, []byte, error) {
	var body io.Reader = http.NoBody
	rng := fmt.Sprintf("bytes */%d", size)
	if n > 0 {
		body = io.NewSectionReader(f, from, n)
		rng = fmt.Sprintf("bytes %d-%d/%d", from, from+n-1, size)
	}
	req, err := http.NewRequestWithContext(ctx, "PUT", session, body)
	if err != nil {
		return nil, nil, err
	}
	req.ContentLength = n
	req.Header.Set("Content-Range", rng)
	return send(client, req)
}

// rangeEnd is how many bytes a session has, from its Range header
// ("bytes=0-N"; none: 0).
func rangeEnd(h string) (int64, error) {
	if h == "" {
		return 0, nil
	}
	_, last, ok := strings.Cut(strings.TrimPrefix(h, "bytes="), "-")
	n, err := strconv.ParseInt(last, 10, 64)
	if !ok || err != nil || !strings.HasPrefix(h, "bytes=0-") {
		return 0, fmt.Errorf("an upload Range header %q", h)
	}
	return n + 1, nil
}

func uploadError(res *http.Response, body []byte) error {
	msg := strings.TrimSpace(string(body))
	if len(msg) > 300 {
		msg = msg[:300] + "..."
	}
	return fmt.Errorf("%s: %s", res.Status, msg)
}

// files is "1 file", "2 files".
func files(n int) string {
	if n == 1 {
		return "1 file"
	}
	return fmt.Sprintf("%d files", n)
}

// Bytes is n as a short size: "512 B", "5.2 MB", "1.07 GB" (SI units).
func Bytes(n int64) string {
	switch {
	case n < 1000:
		return fmt.Sprintf("%d B", n)
	case n < 1000*1000:
		return fmt.Sprintf("%.1f kB", float64(n)/1e3)
	case n < 1000*1000*1000:
		return fmt.Sprintf("%.1f MB", float64(n)/1e6)
	default:
		return fmt.Sprintf("%.2f GB", float64(n)/1e9)
	}
}

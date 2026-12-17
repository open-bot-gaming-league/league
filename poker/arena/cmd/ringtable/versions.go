package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"sync"
	"sync/atomic"
	"time"
	"unicode"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// A chair may hold one of a coach's checked versions of their bot
// (api/chair, to "version"; api/restore), as well as a bot from the pool.
// The server keeps no bot files and holds no credentials: its caller says
// where each version's files are, as short-lived signed URLs, and the
// server brings them down, checks each module and data against its sha
// before anything is compiled, and loads the version while the table goes
// on (session.Fetcher: every file first, then each distinct module
// compiled, all at once). Until it has loaded, its chair shows it loading
// and the table deals no hand it would play (waitsToLoad). A version that
// does not load stops, as a bot that faults does: it stands up before the
// next hand and a bot drawn from the pool takes its chair.

// version is a coach's version as a chair takes it: its name at the table,
// its module's and its data's shas, its peak memory as the league measured
// it when it checked it, and where its files are. A snapshot names it
// without its files: a signed URL lives a few minutes, so the caller gives
// fresh ones to each restore.
type version struct {
	Name   string        `json:"name"`
	Module string        `json:"module"`
	Data   string        `json:"data,omitempty"`
	Peak   uint64        `json:"peak"` // bytes; a version never measured is refused
	Files  *versionFiles `json:"files,omitempty"`
}

// versionFiles is where a version's files are: its module, the league's
// artifact of it (none: ""), and each data file by its path in the data.
type versionFiles struct {
	Module string            `json:"module"`
	Native string            `json:"native,omitempty"`
	Data   map[string]string `json:"data,omitempty"`
}

// maxVersionName is the most characters of a version's name.
const maxVersionName = 48

// loadWithin is how long a load may take to bring its files down: well
// inside a signed URL's life.
const loadWithin = 3 * time.Minute

// maxFile is the most bytes one file of a version may have: a module is at
// most 64 MiB, a bot's data 128 MiB in all.
const maxFile = 128 << 20

// valid refuses a version that can't be loaded as it is given: no name, a
// name the page could not show, no files (with files), or no measured
// peak. The shas are checked against what comes down.
func (v *version) valid(files bool) error {
	switch {
	case v.Name == "" || len([]rune(v.Name)) > maxVersionName:
		return fmt.Errorf("a version's name is 1 to %d characters, not %q", maxVersionName, v.Name)
	case v.Module == "":
		return fmt.Errorf("version %q has no module sha", v.Name)
	case v.Peak == 0:
		return fmt.Errorf("version %q has no measured memory: the league measures a version when it checks it, and one never measured can't sit at a table", v.Name)
	case files && (v.Files == nil || v.Files.Module == "" || v.Data != "" && len(v.Files.Data) == 0):
		return fmt.Errorf("version %q: where its module and data are", v.Name)
	case !files && v.Files != nil:
		return fmt.Errorf("version %q: a snapshot gives no files", v.Name)
	}
	for _, r := range v.Name {
		if unicode.IsControl(r) {
			return fmt.Errorf("a version's name has no control characters: %q", v.Name)
		}
	}
	return nil
}

// reserve is the memory a seat of a version is limited to, and holds of
// the server's from its load until it closes: twice its measured peak,
// at least 256 MiB (session.ChallengerReserve, as a challenger's in a
// session, whose peak was seen the same way). A version that outgrows it
// faults, and a bot from the pool takes its chair. With data the seat is
// limited to less (session.SeatWithin), so this bounds what it holds.
func (v *version) reserve() uint64 { return session.ChallengerReserve(v.Peak, 0) }

// toVersion gives chair c to a coach's version v from the next hand, or as
// soon after as it has loaded: the chair's sitter plays on until then.
// It is refused busy if the server has no room for its memory.
func (s *server) toVersion(tb *table, c int, v version) error {
	if err := v.valid(true); err != nil {
		return refuse(http.StatusBadRequest, "%v", err)
	}
	p, err := tb.pending(v)
	if err != nil {
		return err
	}
	s.leave(tb, c)
	if err := tb.queue(c, p); err != nil {
		return err
	}
	s.load(tb, []*player{p}, []version{v})
	return nil
}

// pending is a new seat for version v, still loading (s.load), its whole
// limit taken from the server's memory.
func (tb *table) pending(v version) (*player, error) {
	r := v.reserve()
	if !tb.mem.take(r) {
		return nil, busy("this server has no room for %s right now: try again in a minute", v.Name)
	}
	v.Files = nil // kept without its URLs: they are for this load only
	p := tb.sit(loadingBot{}, v.Name)
	p.version, p.loading, p.limit, p.held, p.mem = &v, true, r, r, tb.mem
	return p, nil
}

// load loads the versions vs into their seats ps, apart from any request:
// every version's files come down first, then their modules compile at
// once. Each seat then has its bot, under the table's lock; one that did
// not load has a bot that stopped as it loaded (unloadedBot). A seat that
// has closed meanwhile (it was given to someone else, or its table closed)
// still holds its memory until then: its load closes the bot it made and
// gives the memory back. s.loading counts the loads under way. The caller
// holds tb.mu.
func (s *server) load(tb *table, ps []*player, vs []version) {
	for _, p := range ps {
		p.loadStarted = true
		s.hold(p)
	}
	wants := make([]session.Want, len(vs))
	for i, v := range vs {
		wants[i] = session.Want{Entrant: session.Entrant{Name: v.Name, Module: v.Module, Data: v.Data},
			From: session.Where{Module: v.Files.Module, Native: v.Files.Native, Data: v.Files.Data}}
	}
	s.loading.Add(1)
	go func() {
		defer s.loading.Done()
		ctx, cancel := context.WithTimeout(context.Background(), loadWithin)
		defer cancel()
		var loaded []session.Loaded
		if s.versions.Work == "" { // a server made without a place for files: none come down
			for range wants {
				loaded = append(loaded, session.Loaded{Err: errors.New("this server keeps no versions' files")})
			}
		} else {
			loaded = s.versions.Fetch(ctx, wants)
		}
		bots := make([]sdk.Bot, len(ps))
		var wg sync.WaitGroup
		for i, l := range loaded {
			if l.Err != nil {
				bots[i] = unloadedBot{&arena.Fault{Kind: arena.FaultHost, Detail: "it did not load: " + l.Err.Error()}}
				continue
			}
			wg.Add(1)
			go func() {
				defer wg.Done()
				b, err := l.StartWithin(ps[i].limit)
				if err != nil {
					bots[i] = unloadedBot{&arena.Fault{Kind: arena.FaultStart, Detail: err.Error()}}
					return
				}
				bots[i] = b
			}()
		}
		wg.Wait()
		tb.mu.Lock()
		defer tb.mu.Unlock()
		for i, p := range ps {
			p.module = loaded[i].Module // nil if it did not load
			if p.closed {
				if c, ok := bots[i].(interface{ Close() error }); ok {
					c.Close()
				}
				p.loading = false
				p.mem.give(p.held)
				p.held = 0
				p.letGo()
				continue
			}
			p.Bot, p.loading = bots[i], false
			if f := p.Fault(); f != nil {
				tb.log.Info("version did not load", "table", tb.id, "bot", p.name, "module", vs[i].Module, "fault", string(f.Kind), "detail", f.Detail)
			}
		}
	}()
}

// kept counts, by sha, the seats that hold each module's and data's files
// (session.Fetcher), from a seat's load beginning (hold) until the seat
// has closed and its load has ended (letGo). The last seat to let go of a
// module or a data deletes its files: a long-running server keeps on disk
// only what its tables seat. One seated again is brought down again. Each
// seat lets go of the program it was loaded with too (Fetcher.LetGo): one
// no seat holds is kept compiled, ready to seat again, among the last ones
// let go (session.Fetcher.Ready); past those, a long-running server would
// keep one for every version it ever seated.
type kept struct {
	mu      sync.Mutex
	modules map[string]int
	data    map[string]int
}

// hold counts p's version as held by p, which lets go of it (letGo).
func (s *server) hold(p *player) {
	s.kept.mu.Lock()
	defer s.kept.mu.Unlock()
	if s.kept.modules == nil {
		s.kept.modules, s.kept.data = map[string]int{}, map[string]int{}
	}
	s.kept.modules[p.version.Module]++
	if p.version.Data != "" {
		s.kept.data[p.version.Data]++
	}
	p.keeps = s
}

// letGo is p's seat done with its version: it has closed, and its load
// has ended. The caller holds p's table's lock.
func (p *player) letGo() {
	s := p.keeps
	if s == nil {
		return
	}
	p.keeps = nil
	s.versions.LetGo(p.module)
	p.module = nil
	k := &s.kept
	k.mu.Lock()
	defer k.mu.Unlock()
	module, data := p.version.Module, p.version.Data
	if k.modules[module]--; k.modules[module] > 0 {
		module = ""
	} else {
		delete(k.modules, module)
	}
	if data != "" {
		if k.data[data]--; k.data[data] > 0 {
			data = ""
		} else {
			delete(k.data, data)
		}
	}
	if module == "" && data == "" {
		return
	}
	// Under k.mu: a seat that holds either again (hold) brings it down
	// only once it is gone.
	if err := s.versions.Release(module, data); err != nil {
		s.log.Warn("version not released", "module", module, "data", data, "err", err.Error())
		return
	}
	s.log.Info("version's files deleted", "module", module, "data", data)
}

// waitsToLoad says whether the table waits for a bot still loading before
// it can play on: in a hand, one sitting at the table; between hands, one
// in the next hand's lineup (queued for a chair, or sitting in one no one
// is queued for). The caller holds tb.mu.
func (tb *table) waitsToLoad() bool {
	h, _ := tb.t.Hand()
	between := h == nil || h.Over()
	for c := range seats {
		p := tb.t.Seated(c).Player.(*player)
		if q := tb.next[c]; between && q != nil && !q.closed {
			p = q
		}
		if p.loading {
			return true
		}
	}
	return false
}

// loadingBot is a version's seat until its bot has loaded. The table never
// asks it for a move (waitsToLoad); if it did, it would check or fold.
type loadingBot struct{}

func (loadingBot) Act(s sdk.State) sdk.Action { return s.CheckOrFold() }

// unloadedBot is a version that did not load: it has stopped (its Fault
// says why), so the table stands it up before the next hand, and a bot
// from the pool takes its chair. In a hand still in play it checks or
// folds.
type unloadedBot struct{ fault *arena.Fault }

func (u unloadedBot) Act(s sdk.State) sdk.Action { return s.CheckOrFold() }
func (u unloadedBot) Fault() *arena.Fault        { return u.fault }

// budget is the memory the server's seats may hold in all (-memory): each
// seat holds its whole limit from the moment its sandbox is made (seat,
// pending) until it closes, and each table one spare seat's (holdSpare)
// until it closes. A table's spare is itself a budget, which a
// replacement takes from when the server's has no room. A nil budget has
// no limit.
type budget struct {
	limit uint64
	used  atomic.Uint64
}

// take takes n bytes, unless that would hold more than the limit.
func (b *budget) take(n uint64) bool {
	if b == nil {
		return true
	}
	for {
		used := b.used.Load()
		if used+n > b.limit {
			return false
		}
		if b.used.CompareAndSwap(used, used+n) {
			return true
		}
	}
}

// give gives n bytes back.
func (b *budget) give(n uint64) {
	if b != nil {
		b.used.Add(-n)
	}
}

// urlSource brings a version's files down from the signed URLs its
// caller gives: https only (with local, http to this machine too:
// -local-files), never following a redirect. Its errors are its own
// words, the URL's scheme and host (never its path or its query, which
// holds the signature) and a status code: never the HTTP client's or the
// far end's text, which might quote the URL.
type urlSource struct {
	client *http.Client
	max    int64 // the most bytes a file may have
	local  bool  // http to this machine is let in too: -local-files (the local stack's web), or a test's server
}

// newURLSource is a urlSource whose client follows no redirect: the URL
// checked is the only one asked.
func newURLSource(max int64) urlSource {
	return urlSource{max: max, client: &http.Client{
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

func (u urlSource) Fetch(ctx context.Context, from, path string) error {
	at, err := url.Parse(from)
	if err != nil {
		return errors.New("a file's place is not a URL")
	}
	// Its host only: a path names where the league keeps an account's
	// files, which a seat's fault would show to anyone at the table.
	shown := at.Scheme + "://" + at.Host
	if at.Scheme != "https" && !(u.local && at.Scheme == "http" && loopback(at.Hostname())) {
		return fmt.Errorf("%s: a file comes from an https URL", shown)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, from, nil)
	if err != nil {
		return fmt.Errorf("%s: not a request that can be sent", shown)
	}
	resp, err := u.client.Do(req)
	if err != nil {
		if ctx.Err() != nil {
			return fmt.Errorf("GET %s: no answer in time", shown)
		}
		return fmt.Errorf("GET %s: no answer", shown)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("GET %s: status %d", shown, resp.StatusCode)
	}
	out, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o644)
	if err != nil {
		return err
	}
	n, err := io.Copy(out, io.LimitReader(resp.Body, u.max+1))
	cerr := out.Close()
	switch {
	case err != nil:
		return fmt.Errorf("GET %s: the answer broke off", shown)
	case cerr != nil:
		return cerr
	case n > u.max:
		return fmt.Errorf("GET %s: more than %d bytes", shown, u.max)
	}
	return nil
}

// loopback says whether host is this machine.
func loopback(host string) bool {
	if host == "localhost" {
		return true
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

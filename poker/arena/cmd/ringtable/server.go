package main

import (
	"bytes"
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"net/http"
	"os"
	"reflect"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// seats is how many chairs a table has.
const seats = 6

// entrant is a bot in the pool: its name, and how to seat a fresh one.
type entrant struct {
	Name        string
	module      string // its module's sha, for the log
	precompiled bool   // loaded from its native artifact, for the log
	reserve     uint64 // the memory each of its seats is limited to with -memory (0 without): a chair holds the pool's largest (chairBase)
	Seat        func() (sdk.Bot, error)
}

// player is a seated bot with the name the page shows for it.
type player struct {
	sdk.Bot
	name   string
	owner  bool // the owner's seat: "Host" to anyone else
	pooled int  // 1 + its index in the pool; 0 for a person or an agent
	closed bool // its sandbox is closed: it has stood up, or never sat
	drawn  bool // queued by a random draw (draw), not by name: settle may draw again
	// version is the coach's version this seat is (versions.go), nil for
	// a bot from the pool or a person; loading says its bot is still
	// being loaded: the table deals no hand it would play (waitsToLoad).
	version *version
	loading bool
	// limit is its sandbox's memory limit with -memory (0: Limits' own).
	// held is what it holds of the server's memory itself, given back
	// when its sandbox closes (for a version still loading, loadStarted,
	// when its load has finished): its whole limit while it waits for a
	// chair, beside whoever sits there; once it sits (covered), only what
	// its limit passes its chair's share (chairBase), which the table
	// holds for whoever sits in the chair.
	limit       uint64
	held        uint64
	covered     bool
	mem         *budget
	loadStarted bool
}

// Fault passes on the bot's fault, so that the table stands up a bot that
// has stopped for good.
func (p *player) Fault() *arena.Fault {
	if f, ok := p.Bot.(session.Faulter); ok {
		return f.Fault()
	}
	return nil
}

// Submits passes on whether the seat's moves come by act: a person's do.
func (p *player) Submits() bool {
	s, ok := p.Bot.(session.Submitter)
	return ok && s.Submits()
}

func (p *player) close() {
	if p.closed {
		return
	}
	p.closed = true
	if p.loading && p.loadStarted {
		return // its load still holds what it took: load closes what it made and gives it back
	}
	if c, ok := p.Bot.(interface{ Close() error }); ok {
		c.Close()
	}
	p.mem.give(p.held)
	p.held = 0
}

// cover moves what a player holds to its chair's share once it sits:
// it keeps only what its limit passes the share, and gives back the
// rest. The caller holds tb.mu.
func (tb *table) cover(p *player) {
	if p.covered {
		return
	}
	p.covered = true
	keep := p.limit - min(p.limit, tb.chairMem)
	if p.held > keep {
		p.mem.give(p.held - keep)
		p.held = keep
	}
}

// coverSeated covers each chair's sitter (cover): run after the table
// moves on, which seats who was queued. Until then a sitter newly seated
// is counted twice, its whole limit and its chair's share: more than it
// holds, never less. The caller holds tb.mu.
func (tb *table) coverSeated() {
	for c := range seats {
		tb.cover(tb.t.Seated(c).Player.(*player))
	}
}

type server struct {
	pool      []entrant
	hands     int
	maxTables int
	idle      time.Duration
	now       func() time.Time
	seed      func() uint64 // a table's seed when none is given

	log *slog.Logger // a JSON line when a seat faults and when a table ends (report)

	// snapshots: every answer that changed a table carries its snapshot,
	// and api/restore takes one back (snapshot.go). For a server whose only
	// caller keeps them and takes them off before anything reaches a page:
	// a snapshot holds the table's seed.
	snapshots bool

	// mem is the memory the server's seats may hold in all (-memory): a
	// table, a restore or a seat change that would hold more is refused,
	// busy (503). nil: no limit.
	mem *budget
	// versions loads the coaches' versions a chair is given (versions.go).
	versions session.Fetcher

	mu     sync.Mutex
	tables map[string]*table
	mine   map[string]string // each owner's play table: the one they opened last
	codes  map[string]string // each seat code's table (seats.go)
	// restoring is the tables being restored (api/restore), by id.
	restoring map[string]bool
	// opening counts the tables admitted (admit) and not yet added.
	opening int
	// loading counts the loads of versions under way (load).
	loading sync.WaitGroup
}

func newServer(pool []entrant, hands, maxTables int, idle time.Duration) *server {
	lg := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	return &server{pool: pool, hands: hands, maxTables: maxTables, idle: idle, now: time.Now, seed: randomSeed,
		log: lg, tables: map[string]*table{}, mine: map[string]string{}, codes: map[string]string{},
		restoring: map[string]bool{},
		// Work is set by main (-work), and by a test.
		versions: session.Fetcher{Source: newURLSource(maxFile), Now: time.Now, Log: lg}}
}

// newCopy names a new copy of a table (table.copy): 16 hex digits no
// other copy will have.
func newCopy() string {
	var b [8]byte
	rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

// randomSeed is a seed no one can guess: never 0, which asks for one.
func randomSeed() uint64 {
	var b [8]byte
	rand.Read(b[:])
	return binary.LittleEndian.Uint64(b[:]) | 1
}

// table is one table, watched or played.
type table struct {
	mu       sync.Mutex
	id       string
	owner    string // at a table with an owner, who opened it: only they may see it or move it on
	owned    bool   // it has an owner, who says who holds its chairs (seats.go): a table with a person, or one they only watch for now
	seed     uint64
	you      int             // the owner's chair, or -1 while they hold none (watching) and at a table only watched
	me       *player         // the owner's seat, in chair you; nil until they sit down
	stood    bool            // the owner sits in no chair (seats.go): a bot holds chair you
	ais      map[int]*ai     // the chairs the owner has given to AIs, by chair (seats.go)
	next     map[int]*player // who sits down in each chair at the next hand (queue)
	since    time.Time       // when the decision waiting for a person began
	now      func() time.Time
	pool     []entrant    // to seat a bot where an AI was
	unloaded map[int]bool // pool bots that failed to load here, by pooled (draw)
	mem      *budget      // the server's (server.mem)
	base     uint64       // what the table holds of mem for its chairs (holdChairs), given back as it closes
	chairMem uint64       // each chair's share of base: the pool's largest seat (chairBase)
	swapped  int          // the bots seated so far where an AI was
	t        *session.Table
	seq      int64     // the snapshots the table has emitted (snapshot.go)
	copy     string    // this server's copy of the table: made new as the table opens or is restored (snapshot.go)
	copyAt   int64     // the seq the copy began at: 0 for a new table, the snapshot's for one restored
	players  []*player // every bot that has sat here, to close
	names    map[string]bool
	used     atomic.Int64 // when it was last asked about, unix nanoseconds: read without mu
	closed   bool         // evicted: a request that found it before then gets 404
	log      *slog.Logger
	logged   map[int]bool  // the entries (by Result index) whose fault report has logged
	reset    *reset        // the owner's last Reset stats (seats.go), or nil
	lines    []logLine     // the hand log's last maxLog lines (tablelog.go)
	logged0  int           // the last hand in lines
	left     [seats]string // each chair's notice: who stopped there, and why (tablelog.go)
}

func (s *server) handler(page fs.FS) http.Handler {
	m := http.NewServeMux()
	m.Handle("GET /", http.FileServerFS(page))
	m.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) { fmt.Fprintln(w, "ok") })
	m.HandleFunc("GET /api/info", s.api(func(r *http.Request) (any, error) { return s.info(r.URL.Query().Get("owner")), nil }))
	m.HandleFunc("POST /api/new", s.api(s.newTable))
	m.HandleFunc("GET /api/state", s.api(func(r *http.Request) (any, error) {
		q := r.URL.Query()
		tb, you, err := s.open(q.Get("table"), q.Get("owner"), q.Get("seat"))
		if err != nil {
			return nil, err
		}
		defer tb.mu.Unlock()
		st := tb.view(you, q.Get("seat") == "")
		st.Log = tb.logFor(q.Get("seat") == "") // a state read only: the page shows it on load, and adds to it from then on
		return st, nil
	}))
	m.HandleFunc("POST /api/next", s.api(s.next))
	m.HandleFunc("POST /api/act", s.api(s.act))
	m.HandleFunc("POST /api/chair", s.api(s.chair))
	m.HandleFunc("POST /api/reset", s.api(s.resetStats))
	m.HandleFunc("POST /api/join", s.api(s.join))
	m.HandleFunc("POST /api/restore", s.api(s.restore))
	m.HandleFunc("POST /api/drop", s.api(s.dropTable))
	m.HandleFunc("POST /api/give", s.api(s.give))
	return m
}

// apiError is an error with its HTTP status. busy marks a server with no
// room for what was asked (503): its answer says {"busy": true}, so the
// caller may ask another.
type apiError struct {
	status int
	msg    string
	busy   bool
}

func (e apiError) Error() string { return e.msg }

func refuse(status int, format string, args ...any) error {
	return apiError{status: status, msg: fmt.Sprintf(format, args...)}
}

// busy refuses what the server has no room for.
func busy(format string, args ...any) error {
	return apiError{status: http.StatusServiceUnavailable, msg: fmt.Sprintf(format, args...), busy: true}
}

func (s *server) api(fn func(*http.Request) (any, error)) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		v, err := fn(r)
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		if err != nil {
			status := http.StatusInternalServerError
			var ae apiError
			if errors.As(err, &ae) {
				status = ae.status
			}
			w.WriteHeader(status)
			v = map[string]any{"error": err.Error()}
			if ae.busy {
				v = map[string]any{"error": err.Error(), "busy": true}
			}
		}
		json.NewEncoder(w).Encode(v)
	}
}

type info struct {
	Seats      int      `json:"seats"`
	SmallBlind int      `json:"smallBlind"`
	BigBlind   int      `json:"bigBlind"`
	BuyIn      int      `json:"buyIn"`
	Hands      int      `json:"hands"` // the most a table plays
	Pool       []string `json:"pool"`
	Mine       string   `json:"mine,omitempty"`     // the owner's table to play at, if they have one open
	Versions   bool     `json:"versions,omitempty"` // a chair may hold a coach's version: only with -snapshots
}

// info is the server's settings and, for an owner, their play table's id.
func (s *server) info(owner string) info {
	in := info{Seats: seats, SmallBlind: session.SmallBlind, BigBlind: session.BigBlind, BuyIn: session.BuyIn, Hands: s.hands, Versions: s.snapshots}
	if owner != "" {
		s.mu.Lock()
		if s.tables[s.mine[owner]] != nil {
			in.Mine = s.mine[owner]
		}
		s.mu.Unlock()
	}
	for _, e := range s.pool {
		in.Pool = append(in.Pool, e.Name)
	}
	return in
}

// body decodes a request's JSON body into v, a pointer to a struct. Every
// key must be one of its fields spelled exactly as its json tag, and named
// once: Go's decoder would take "Owner" for "owner", and of a key given
// twice it keeps the last, so either would let a second value stand in
// for the first.
func body(r *http.Request, v any) error {
	return bodyWithin(r, v, 1<<16)
}

// bodyWithin is body for a request of at most max bytes.
func bodyWithin(r *http.Request, v any, max int64) error {
	raw, err := io.ReadAll(http.MaxBytesReader(nil, r.Body, max))
	if err != nil {
		return refuse(http.StatusBadRequest, "bad request body: %v", err)
	}
	fields := map[string]bool{}
	st := reflect.TypeOf(v).Elem()
	for i := range st.NumField() {
		name, _, _ := strings.Cut(st.Field(i).Tag.Get("json"), ",")
		fields[name] = true
	}
	if err := keysOnce(raw, fields); err != nil {
		return refuse(http.StatusBadRequest, "bad request body: %v", err)
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	if err := d.Decode(v); err != nil {
		return refuse(http.StatusBadRequest, "bad request body: %v", err)
	}
	return nil
}

// keysOnce checks that raw is one JSON object, and nothing after it, whose
// keys are each in fields, and each given once.
func keysOnce(raw []byte, fields map[string]bool) error {
	d := json.NewDecoder(bytes.NewReader(raw))
	if t, err := d.Token(); err != nil || t != json.Delim('{') {
		return fmt.Errorf("not a JSON object")
	}
	seen := map[string]bool{}
	for d.More() {
		t, err := d.Token()
		if err != nil {
			return err
		}
		k := t.(string)
		if !fields[k] {
			return fmt.Errorf("unknown field %q", k)
		}
		if seen[k] {
			return fmt.Errorf("field %q given twice", k)
		}
		seen[k] = true
		var skip json.RawMessage
		if err := d.Decode(&skip); err != nil {
			return err
		}
	}
	if _, err := d.Token(); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return fmt.Errorf("more than one JSON value")
	}
	return nil
}

// newTable opens a table: {seed, play, owner}. seed is a decimal string
// (any, if "0" or left out). Its six chairs are the pool in an order the
// seed shuffles, round and round if the pool has fewer than six bots; a
// bot that stands up is replaced by a draw from the pool's bots not at the
// table (draw). With play, the
// person sits in chair 0 and the other five are drawn as before. owner is
// whoever opened the table (the proxy in front of the server sets it). A
// table with play, or one an owner opens with no seed, is the owner's: it
// answers only requests that name the same owner, its seed is the server's
// own and is never shown (it would show every card), and the owner says
// who holds its chairs (api/chair), sitting down at it when they like. A
// table opened with a seed, or with no owner and no play, is only watched:
// anyone with its id may watch it.
func (s *server) newTable(r *http.Request) (any, error) {
	var q struct {
		Seed  uint64 `json:"seed,string"` // a decimal string: a JavaScript number cannot hold every uint64
		Play  bool   `json:"play"`
		Owner string `json:"owner"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Play && q.Seed != 0 {
		return nil, refuse(http.StatusBadRequest, "a table you play at draws its own seed: a seed you know would show you every card")
	}
	// A table only watched by an owner is still theirs: they may sit down at it. Its seed is drawn here
	// and never shown, as a play table's, since a seed would show the sitter every card. A seed given
	// makes a table only watched, for anyone with its id.
	owned := q.Play || q.Owner != "" && q.Seed == 0
	if q.Seed == 0 {
		q.Seed = s.seed()
	}
	owner := ""
	if owned {
		owner = q.Owner
	}
	if err := s.admit(owner); err != nil {
		return nil, err
	}
	added := false
	defer func() {
		if !added {
			s.unadmit()
		}
	}()
	var id [8]byte
	rand.Read(id[:])
	tb := &table{id: hex.EncodeToString(id[:]), seed: q.Seed, you: -1, names: map[string]bool{}, log: s.log, logged: map[int]bool{},
		ais: map[int]*ai{}, next: map[int]*player{}, now: s.now, pool: s.pool, unloaded: map[int]bool{}, copy: newCopy()}
	if err := s.holdChairs(tb); err != nil {
		return nil, err
	}
	if owned {
		tb.owner, tb.owned = q.Owner, true
		// The owner's names, reserved before any bot or AI sits: "You" to the
		// owner, "Host" to anyone else, whether they sit down now or later.
		tb.claim("You")
		tb.claim(host)
	}
	tb.used.Store(s.now().UnixNano())
	order := shuffle(q.Seed, len(s.pool))
	ps := make([]sdk.Bot, seats)
	bots := 0 // the chairs drawn from the pool so far
	for i := range ps {
		if q.Play && i == 0 {
			tb.me = &player{Bot: &person{}, name: "You", owner: true} // its names reserved above
			tb.players = append(tb.players, tb.me)
			ps[i], tb.you = tb.me, 0
			continue
		}
		p, err := tb.fill(order[bots%len(order)])
		bots++
		if err != nil {
			tb.close()
			return nil, err
		}
		ps[i] = p
	}
	t, err := session.NewTable(tb.config(ps, s.hands))
	if err != nil {
		tb.close()
		return nil, err
	}
	tb.t = t
	st := s.saved(tb, tb.view(tb.you, true)) // before add: from then on another request can find it
	s.add(tb)
	added = true
	return st, nil
}

// config is the session table of tb, with players in its chairs. A live
// table is for no one seat. Every seat that goes bust buys in again in
// place, keeping its name and its net, bots as well as the owner and an
// agent at a seat: the table's numbers are each chair's whole story,
// losses included. A bot that stops for good (a fault) stands up and a
// fresh one from the pool takes its chair.
func (tb *table) config(players []sdk.Bot, hands int) session.Config {
	return session.Config{
		Seed:       tb.seed,
		Players:    players,
		Challenger: session.NoChallenger,
		HandCap:    hands,
		Retire: func(b sdk.Bot) { // free a bot's sandbox before another takes its chair
			if p, ok := b.(*player); ok {
				if f := p.Fault(); f != nil && f.Decision == 0 && p.pooled > 0 {
					tb.unloaded[p.pooled] = true // its data is missing or wrong: draw others
				}
				p.close()
			}
		},
		Replace: func(k int) (sdk.Bot, error) {
			// Its chair's share holds any pool bot (holdChairs), and the
			// faulted one has closed (Retire): a replacement is never
			// refused for want of room.
			return tb.fill(tb.draw(tb.seed, k, -1))
		},
	}
}

// shuffle is 0..n-1 in an order that depends only on seed.
func shuffle(seed uint64, n int) []int {
	order := make([]int, n)
	for i := range order {
		order[i] = i
	}
	// Fisher-Yates, drawing with the seed mixed with a constant so that the
	// order and the replacement draws are unrelated.
	for i := n - 1; i > 0; i-- {
		j := session.Draw(seed^0x9e3779b97f4a7c15, i, i+1)
		order[i], order[j] = order[j], order[i]
	}
	return order
}

// seat makes a fresh bot of pool bot i's, under a name not yet used at
// the table (the second Bass is "Bass 2"), to queue for a chair: it holds
// its whole limit of the server's memory beside whoever sits there now,
// refused busy if there is no room, until it sits (cover).
func (tb *table) seat(i int) (*player, error) {
	e := &tb.pool[i]
	if !tb.mem.take(e.reserve) {
		return nil, busy("this server has no room for another bot right now: try again in a minute")
	}
	p, err := tb.fill(i)
	if err != nil {
		tb.mem.give(e.reserve)
		return nil, err
	}
	p.held, p.covered = e.reserve, false
	return p, nil
}

// fill is seat for a bot that sits down at once in a chair no live sandbox
// holds (a new table's, a restored one's, a faulted bot's once it has
// closed): its chair's share holds it, so it takes nothing more.
func (tb *table) fill(i int) (*player, error) {
	e := &tb.pool[i]
	b, err := e.Seat()
	if err != nil {
		return nil, err
	}
	p := tb.sit(b, e.Name)
	p.pooled, p.limit, p.mem, p.covered = i+1, e.reserve, tb.mem, true
	return p, nil
}

// chairBase is a chair's share of the server's memory (-memory): the most
// any pool bot's seat is limited to. Every chair holds it, whoever sits
// there, so that a bot from the pool can always take a chair whose sitter
// stopped (a fault, a version that did not load) without passing -memory,
// and without waiting for another table to give memory back. A person's
// chair holds it too: it may go to a bot at any time.
func (s *server) chairBase() uint64 {
	var most uint64
	for _, e := range s.pool {
		most = max(most, e.reserve)
	}
	return most
}

// holdChairs takes the memory tb's chairs hold (chairBase each) from the
// server's, or refuses busy; the table gives it back as it closes.
func (s *server) holdChairs(tb *table) error {
	tb.mem, tb.chairMem = s.mem, s.chairBase()
	if !s.mem.take(seats * tb.chairMem) {
		return busy("this server has no room for another table right now: try again in a minute")
	}
	tb.base = seats * tb.chairMem
	return nil
}

// settle, before a deal, draws again for each chair whose queued bot was
// a random draw and is now also in another chair of the next-hand lineup.
// The lineup can change after a draw: an arrival cancelled after another
// chair's draw gives its chair back to the bot sitting there, which that
// draw was free to pick. A bot that can't start keeps the earlier pick.
func (tb *table) settle() {
	for c := range seats {
		p := tb.next[c]
		if p == nil || !p.drawn || p.closed || tb.t.Seated(c).Player == p {
			continue
		}
		twice := false
		for ch := range seats {
			q := tb.next[ch]
			if q == nil || q.closed {
				q, _ = tb.t.Seated(ch).Player.(*player)
			}
			twice = twice || ch != c && q != nil && !q.closed && q.pooled == p.pooled
		}
		if !twice {
			continue
		}
		i := tb.draw(tb.seed^0x5ea7, tb.swapped, c)
		tb.swapped++
		if i+1 == p.pooled {
			continue
		}
		if again, err := tb.seat(i); err == nil {
			again.drawn = true
			tb.queue(c, again)
		}
	}
}

// draw is the pool index of a bot to fill chair c (-1: a chair whose
// sitter has already stood up): the kth draw from seed among the pool's
// bots not in the table's next-hand lineup, and not one that failed to
// load at this table (unloaded). The lineup is each other chair's bot at
// the next hand: the one queued for it, else the one sitting there; chair
// c's own sitter and queued bot are leaving, so they don't count. So a
// table holds no bot twice while the pool has one to spare (a table of six
// different bots is easier to follow, and holds less memory). When every
// bot that loads is in the lineup, the draw is from those that load, and
// when none has loaded, from the whole pool. The table's own state is
// part of the draw, so a replay with the same seed and the same seat
// changes seats the same bots.
func (tb *table) draw(seed uint64, k, c int) int {
	at := map[int]bool{} // by pooled
	for ch := range seats {
		if ch == c {
			continue
		}
		p := tb.next[ch]
		if p == nil || p.closed {
			p, _ = tb.t.Seated(ch).Player.(*player)
		}
		if p != nil && !p.closed {
			at[p.pooled] = true
		}
	}
	var free, loads []int
	for i := range tb.pool {
		if tb.unloaded[i+1] {
			continue
		}
		loads = append(loads, i)
		if !at[i+1] {
			free = append(free, i)
		}
	}
	switch {
	case len(free) > 0:
		return free[session.Draw(seed, k, len(free))]
	case len(loads) > 0:
		return loads[session.Draw(seed, k, len(loads))]
	}
	return session.Draw(seed, k, len(tb.pool))
}

// sit seats b under its name, or the first of "name 2", "name 3" and so
// on not yet used at the table.
func (tb *table) sit(b sdk.Bot, name string) *player {
	p := &player{Bot: b, name: tb.claim(name)}
	tb.players = append(tb.players, p)
	return p
}

// claim is name, or the first of "name 2", "name 3" and so on not yet used
// at the table, now taken. Names are compared without case, so no two
// seats read alike: an AI that calls itself "host" is "host 2".
func (tb *table) claim(name string) string {
	n := name
	for k := 2; tb.names[strings.ToLower(n)]; k++ {
		n = fmt.Sprintf("%s %d", name, k)
	}
	tb.names[strings.ToLower(n)] = true
	return n
}

// close closes every bot that sat at the table. The caller holds tb.mu,
// or is the only one with tb.
func (tb *table) close() {
	tb.closed = true
	for _, p := range tb.players {
		if !p.closed && p.loading && p.loadStarted && p.covered && tb.base >= tb.chairMem {
			// Its load may still start a sandbox in its chair's share: the
			// share goes with it, and its load gives it back.
			tb.base -= tb.chairMem
			p.held += tb.chairMem
		}
		p.close()
	}
	tb.mem.give(tb.base)
	tb.base = 0
}

// evict closes a table the server has let go of.
func evict(tb *table) {
	tb.mu.Lock()
	defer tb.mu.Unlock()
	tb.close()
}

// admit makes room for a table that owner (none: "") is about to open or
// restore, before its bots are seated: it lets go of the tables idle too
// long, then, on a server with -snapshots, refuses busy (503) when the
// server holds -tables tables already (counting those being opened, and
// not counting the owner's own, which the new one replaces). Its caller
// keeps every table it lets go (snapshots): rather than close one in use,
// which would come straight back, the caller opens the table on another
// server. Without -snapshots, add closes the least recently used instead.
// An admitted table is added (add) or given back (unadmit).
func (s *server) admit(owner string) error {
	s.mu.Lock()
	gone := s.dropIdle()
	open := len(s.tables) + s.opening
	if owner != "" && s.tables[s.mine[owner]] != nil {
		open--
	}
	full := s.snapshots && open >= s.maxTables
	if !full {
		s.opening++
	}
	s.mu.Unlock()
	evictAll(gone)
	if full {
		return busy("this server's tables are full right now: try again in a minute")
	}
	return nil
}

// unadmit gives back a table admitted and never added.
func (s *server) unadmit() {
	s.mu.Lock()
	s.opening--
	s.mu.Unlock()
}

// add keeps tb, which admit admitted, first letting go of tables idle too
// long and, without -snapshots, if there are still too many, the least
// recently used. An owner has one play table: a new one lets go of their
// last. The bots of the tables let go are closed apart from it: closing
// one waits for any hand it is playing, and neither the new table nor any
// other should wait with it.
func (s *server) add(tb *table) {
	s.mu.Lock()
	s.opening--
	var gone []*table
	if tb.owned && tb.owner != "" {
		if last := s.tables[s.mine[tb.owner]]; last != nil {
			s.drop(last)
			gone = append(gone, last)
		}
		s.mine[tb.owner] = tb.id
	}
	gone = append(gone, s.dropIdle()...)
	if !s.snapshots {
		type use struct {
			tb   *table
			used int64
		}
		var open []use
		for _, o := range s.tables {
			open = append(open, use{o, o.used.Load()})
		}
		sort.Slice(open, func(i, j int) bool { return open[i].used < open[j].used })
		for len(open) >= s.maxTables {
			s.drop(open[0].tb)
			gone = append(gone, open[0].tb)
			open = open[1:]
		}
	}
	s.tables[tb.id] = tb
	s.mu.Unlock()
	evictAll(gone)
}

// dropIdle lets go of the tables not asked about for -idle, and answers
// them, to close (evictAll); the caller holds s.mu.
func (s *server) dropIdle() []*table {
	now := s.now()
	var gone []*table
	for _, o := range s.tables {
		if now.Sub(time.Unix(0, o.used.Load())) > s.idle {
			s.drop(o)
			gone = append(gone, o)
		}
	}
	return gone
}

// evictAll closes tables let go of, each apart: closing one waits for any
// hand it is playing, and no request should wait with it.
func evictAll(gone []*table) {
	for _, o := range gone {
		go evict(o)
	}
}

// drop lets go of tb, of its owner's claim to it and of its seat codes;
// the caller holds s.mu.
func (s *server) drop(tb *table) {
	delete(s.tables, tb.id)
	if s.mine[tb.owner] == tb.id {
		delete(s.mine, tb.owner)
	}
	for code, id := range s.codes {
		if id == tb.id {
			delete(s.codes, code)
		}
	}
}

// table is the table id, as owner or the holder of a seat code asks for
// it: a table with a person is its owner's, and a seat code's (seats.go),
// and to anyone else no table at all. No id is the owner's play table, or
// the seat code's table. A request names an owner or a seat, not both.
func (s *server) table(id, owner, code string) (*table, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if code != "" {
		if owner != "" {
			return nil, refuse(http.StatusBadRequest, "a request is the owner's or a seat code's, not both")
		}
		tb := s.tables[s.codes[code]]
		if tb == nil || id != "" && id != tb.id {
			return nil, refuse(http.StatusNotFound, "no table for that seat code: it was removed, it expired before it joined, or its table closed")
		}
		return tb, nil
	}
	if id == "" && owner != "" {
		tb := s.tables[s.mine[owner]]
		if tb == nil {
			return nil, refuse(http.StatusNotFound, "you have no table to play at: open one")
		}
		return tb, nil
	}
	tb := s.tables[id]
	if tb == nil || tb.owned && tb.owner != owner {
		return nil, refuse(http.StatusNotFound, "no table %q: it closed, or the server restarted; open a new one", id)
	}
	return tb, nil
}

// next deals the next hand and plays it: {table, hand, owner}, where hand
// is the number of the hand the page has (0 before the first), so a second
// ask for the same hand is refused (409) rather than skipping one. At a
// table with a person it plays until the person is to act, or the hand is
// over; their moves come by act.
func (s *server) next(r *http.Request) (any, error) {
	var q struct {
		Table string `json:"table"`
		Owner string `json:"owner"`
		Seat  string `json:"seat"`
		Hand  *int   `json:"hand"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Hand == nil {
		return nil, refuse(http.StatusBadRequest, "next needs the hand the page has")
	}
	tb, you, err := s.open(q.Table, q.Owner, q.Seat)
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	h, n := tb.t.Hand()
	_, waits := tb.t.Waiting()
	switch {
	case *q.Hand != n:
		return nil, refuse(http.StatusConflict, "the table is at hand %d, not %d", n, *q.Hand)
	case tb.t.Done():
		return nil, refuse(http.StatusConflict, "the table has ended")
	case waits:
		return nil, refuse(http.StatusConflict, "hand %d is in play: it waits for %s's move (act)", n, tb.name(h.ToAct(), you))
	case tb.waitsToLoad():
		// Nothing changes until every chair's bot has loaded: the same
		// hand again, and the page asks again.
		return tb.view(you, q.Seat == ""), nil
	}
	// A hand in play that waits for no one's move is one a bot still
	// loading held up (waitsToLoad): it plays on from where it stopped.
	if err := tb.advance(); err != nil {
		return nil, err
	}
	tb.acted(q.Seat)
	return s.saved(tb, tb.view(you, q.Seat == "")), nil
}

// open finds the table and locks it, refusing one that has closed, and
// says whose chair the caller's is (you: -1 at a table only watched). The
// caller unlocks it.
func (s *server) open(id, owner, code string) (tb *table, you int, err error) {
	if tb, err = s.table(id, owner, code); err != nil {
		return nil, 0, err
	}
	tb.mu.Lock()
	if tb.closed {
		tb.mu.Unlock()
		return nil, 0, refuse(http.StatusNotFound, "table %q has closed; open a new one", id)
	}
	s.expire(tb)
	if you, err = tb.caller(code); err != nil {
		tb.mu.Unlock()
		return nil, 0, err
	}
	tb.used.Store(s.now().UnixNano())
	return tb, you, nil
}

// advance plays on until the hand is over, the table has ended, or a
// person is to act; or, before anything, while a bot it would need is
// still loading (waitsToLoad): next plays on once it has. The caller
// holds tb.mu.
func (tb *table) advance() error {
	if tb.waitsToLoad() {
		return nil
	}
	if h, _ := tb.t.Hand(); h == nil || h.Over() {
		tb.settle()
	}
	for {
		err := tb.t.Advance()
		tb.coverSeated()
		tb.report()
		if err != nil {
			return err
		}
		h, _ := tb.t.Hand()
		_, waits := tb.t.Waiting()
		if waits {
			tb.since = tb.now()
		}
		if tb.t.Done() || h.Over() || waits {
			return nil
		}
	}
}

// report logs, once each, what the table's operators need to see from
// outside: a seat that faulted (it stands up; its replacement sits down)
// and the table's end. One JSON line each, about the table and its bots
// only: never its owner. Both happen only in Advance (a person's move by
// act plays that move and nothing else), so advance reports after each.
// The caller holds tb.mu.
func (tb *table) report() {
	res := tb.t.Result()
	for i, e := range res.Entries {
		if e.Fault == nil || tb.logged[i] {
			continue
		}
		tb.logged[i] = true
		tb.log.Info("seat fault", "table", tb.id, "seat", e.Chair, "bot", e.Player.(*player).name,
			"fault", string(e.Fault.Kind), "hand", e.Fault.Hand, "decision", e.Fault.Decision, "detail", e.Fault.Detail)
		_, n := tb.t.Hand() // the table's hand; the fault's own Hand counts the bot's
		tb.note(n, e.Chair, "%s stopped: %s", e.Player.(*player).name, e.Fault)
	}
	tb.logHand()
	if tb.t.Done() { // once: a table that has ended is not moved on again (next and act refuse it)
		tb.log.Info("table end", "table", tb.id, "stopped", res.Stopped, "hands", res.Hands)
	}
}

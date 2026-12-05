package main

import (
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"net/http"
	"sort"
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
	Name string
	Seat func() (sdk.Bot, error)
}

// player is a seated bot with the name the page shows for it.
type player struct {
	sdk.Bot
	name string
}

// Fault passes on the bot's fault, so that the table stands up a bot that
// has stopped for good.
func (p *player) Fault() *arena.Fault {
	if f, ok := p.Bot.(session.Faulter); ok {
		return f.Fault()
	}
	return nil
}

func (p *player) close() {
	if c, ok := p.Bot.(interface{ Close() error }); ok {
		c.Close()
	}
}

type server struct {
	pool      []entrant
	hands     int
	maxTables int
	idle      time.Duration
	now       func() time.Time

	mu     sync.Mutex
	tables map[string]*table
}

func newServer(pool []entrant, hands, maxTables int, idle time.Duration) *server {
	return &server{pool: pool, hands: hands, maxTables: maxTables, idle: idle, now: time.Now, tables: map[string]*table{}}
}

// table is one table being watched.
type table struct {
	mu      sync.Mutex
	id      string
	seed    uint64
	t       *session.Table
	players []*player // every bot that has sat here, to close
	names   map[string]bool
	used    atomic.Int64 // when it was last asked about, unix nanoseconds: read without mu
	closed  bool         // evicted: a request that found it before then gets 404
}

func (s *server) handler(page fs.FS) http.Handler {
	m := http.NewServeMux()
	m.Handle("GET /", http.FileServerFS(page))
	m.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) { fmt.Fprintln(w, "ok") })
	m.HandleFunc("GET /api/info", s.api(func(*http.Request) (any, error) { return s.info(), nil }))
	m.HandleFunc("POST /api/new", s.api(s.newTable))
	m.HandleFunc("GET /api/state", s.api(func(r *http.Request) (any, error) {
		tb, err := s.table(r.URL.Query().Get("table"))
		if err != nil {
			return nil, err
		}
		tb.used.Store(s.now().UnixNano())
		tb.mu.Lock()
		defer tb.mu.Unlock()
		return tb.state(), nil
	}))
	m.HandleFunc("POST /api/next", s.api(s.next))
	return m
}

// apiError is an error with its HTTP status.
type apiError struct {
	status int
	msg    string
}

func (e apiError) Error() string { return e.msg }

func refuse(status int, format string, args ...any) error {
	return apiError{status, fmt.Sprintf(format, args...)}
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
			v = map[string]string{"error": err.Error()}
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
}

func (s *server) info() info {
	in := info{Seats: seats, SmallBlind: session.SmallBlind, BigBlind: session.BigBlind, BuyIn: session.BuyIn, Hands: s.hands}
	for _, e := range s.pool {
		in.Pool = append(in.Pool, e.Name)
	}
	return in
}

// body decodes a request's JSON body into v.
func body(r *http.Request, v any) error {
	d := json.NewDecoder(http.MaxBytesReader(nil, r.Body, 1<<16))
	d.DisallowUnknownFields()
	if err := d.Decode(v); err != nil {
		return refuse(http.StatusBadRequest, "bad request body: %v", err)
	}
	return nil
}

// newTable opens a table: {seed}, a decimal string (any, if "0" or left
// out). Its six chairs
// are the pool in an order the seed shuffles, round and round if the pool
// has fewer than six bots; a bot that stands up is replaced by a draw from
// the pool.
func (s *server) newTable(r *http.Request) (any, error) {
	var q struct {
		Seed uint64 `json:"seed,string"` // a decimal string: a JavaScript number cannot hold every uint64
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Seed == 0 {
		var b [8]byte
		rand.Read(b[:])
		q.Seed = binary.LittleEndian.Uint64(b[:]) | 1
	}
	var id [8]byte
	rand.Read(id[:])
	tb := &table{id: hex.EncodeToString(id[:]), seed: q.Seed, names: map[string]bool{}}
	tb.used.Store(s.now().UnixNano())
	order := shuffle(q.Seed, len(s.pool))
	ps := make([]sdk.Bot, seats)
	for i := range ps {
		p, err := tb.seat(s.pool[order[i%len(order)]])
		if err != nil {
			tb.close()
			return nil, err
		}
		ps[i] = p
	}
	t, err := session.NewTable(session.Config{
		Seed:    q.Seed,
		Players: ps,
		HandCap: s.hands,
		Replace: func(k int) (sdk.Bot, error) {
			return tb.seat(s.pool[session.Draw(q.Seed, k, len(s.pool))])
		},
	})
	if err != nil {
		tb.close()
		return nil, err
	}
	tb.t = t
	s.add(tb)
	return tb.state(), nil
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

// seat seats a fresh bot of e's under a name not yet used at the table:
// the second Dove is "Dove 2".
func (tb *table) seat(e entrant) (*player, error) {
	b, err := e.Seat()
	if err != nil {
		return nil, err
	}
	name := e.Name
	for k := 2; tb.names[name]; k++ {
		name = fmt.Sprintf("%s %d", e.Name, k)
	}
	tb.names[name] = true
	p := &player{Bot: b, name: name}
	tb.players = append(tb.players, p)
	return p, nil
}

// close closes every bot that sat at the table. The caller holds tb.mu,
// or is the only one with tb.
func (tb *table) close() {
	tb.closed = true
	for _, p := range tb.players {
		p.close()
	}
}

// evict closes a table the server has let go of.
func evict(tb *table) {
	tb.mu.Lock()
	defer tb.mu.Unlock()
	tb.close()
}

// add keeps tb, first letting go of tables idle too long and, if there are
// still too many, the least recently used. The bots of the tables let go
// are closed apart from it: closing one waits for any hand it is playing,
// and neither the new table nor any other should wait with it.
func (s *server) add(tb *table) {
	s.mu.Lock()
	now := s.now()
	var gone []*table
	type use struct {
		tb   *table
		used int64
	}
	var open []use
	for id, o := range s.tables {
		used := o.used.Load()
		if now.Sub(time.Unix(0, used)) > s.idle {
			delete(s.tables, id)
			gone = append(gone, o)
			continue
		}
		open = append(open, use{o, used})
	}
	sort.Slice(open, func(i, j int) bool { return open[i].used < open[j].used })
	for len(open) >= s.maxTables {
		delete(s.tables, open[0].tb.id)
		gone = append(gone, open[0].tb)
		open = open[1:]
	}
	s.tables[tb.id] = tb
	s.mu.Unlock()
	for _, o := range gone {
		go evict(o) // waits for any hand it is playing; the new table does not
	}
}

func (s *server) table(id string) (*table, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	tb := s.tables[id]
	if tb == nil {
		return nil, refuse(http.StatusNotFound, "no table %q: it closed, or the server restarted; open a new one", id)
	}
	return tb, nil
}

// next plays the next hand: {table, hand}, where hand is the number of the
// hand the page has (0 before the first), so a second ask for the same
// hand is refused (409) rather than skipping one.
func (s *server) next(r *http.Request) (any, error) {
	var q struct {
		Table string `json:"table"`
		Hand  *int   `json:"hand"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Hand == nil {
		return nil, refuse(http.StatusBadRequest, "next needs the hand the page has")
	}
	tb, err := s.table(q.Table)
	if err != nil {
		return nil, err
	}
	tb.mu.Lock()
	defer tb.mu.Unlock()
	if tb.closed {
		return nil, refuse(http.StatusNotFound, "table %q has closed; open a new one", q.Table)
	}
	tb.used.Store(s.now().UnixNano())
	if _, n := tb.t.Hand(); *q.Hand != n {
		return nil, refuse(http.StatusConflict, "the table is at hand %d, not %d", n, *q.Hand)
	}
	if tb.t.Done() {
		return nil, refuse(http.StatusConflict, "the table has ended")
	}
	for {
		if err := tb.t.Advance(); err != nil {
			return nil, err
		}
		h, _ := tb.t.Hand()
		if tb.t.Done() || h.Over() {
			break
		}
		if c, ok := tb.t.Waiting(); ok {
			return nil, fmt.Errorf("ringtable: chair %d waits for a move, and this table has no one to make it", c)
		}
	}
	return tb.state(), nil
}

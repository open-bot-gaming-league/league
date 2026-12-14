package main

import (
	"crypto/rand"
	"encoding/hex"
	"net/http"
	"slices"
	"strings"
	"time"
	"unicode"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// The owner of a play table says who holds each chair (api/chair): they
// themselves (one chair at a time), their agent, both of them at once, or
// a bot. A chair given to an agent gets a seat code, which the owner passes
// to the agent. The code is the agent's whole authority, standing in for
// the owner in state, next and act (as `seat`), and for its own chair
// only: it moves only for that chair, sees only that chair's cards, and
// reaches nothing but this table. An agent joins with it (api/join) and
// sits down at the next hand with a buy-in; the bot there plays out the
// hand in progress. A code given for the owner's own chair ("both") shares
// that chair: owner and agent may each move for it. A code not joined
// within joinWithin dies; a joined one lasts as long as its table, or
// until the owner gives the chair to someone else.

// joinWithin is how long a seat code waits to be joined.
const joinWithin = time.Hour

// maxName is the most characters of a name an AI gives itself.
const maxName = 24

// ai is a chair given to an AI.
type ai struct {
	code   string
	made   time.Time
	p      *person // nil until it joins
	seated *player // its seat at the table, once it joins: the owner's, for a chair they share
	name   string  // what it called itself as it joined
	acted  bool    // it has dealt or moved: a shared chair then shows its name
}

// aiSeat is an AI's chair as state shows it: "invited" (a code not yet
// joined; the owner sees the code and how long it has left), "joining"
// (joined: it sits down at the next hand), or "seated".
type aiSeat struct {
	Status  string `json:"status"`
	Code    string `json:"code,omitempty"`
	Expires int    `json:"expires,omitempty"` // seconds the code has left to be joined
}

// newCode is a seat code: a secret no one can guess, marked as one.
func newCode() string {
	var b [16]byte
	rand.Read(b[:])
	return "seat_" + hex.EncodeToString(b[:])
}

// expired says whether a's code can no longer be joined.
func (tb *table) expired(a *ai) bool {
	return a.p == nil && tb.now().Sub(a.made) >= joinWithin
}

// caller is the chair of whoever holds code (the owner's, for none): the
// chair given to that AI, which must have joined. The caller holds tb.mu.
func (tb *table) caller(code string) (int, error) {
	if code == "" {
		return tb.you, nil
	}
	c, a := tb.byCode(code)
	switch {
	case a == nil:
		return 0, refuse(http.StatusNotFound, "no table for that seat code: it was removed, it expired before it joined, or its table closed")
	case a.p == nil:
		return 0, refuse(http.StatusConflict, "that seat code has not joined: join first (api/join)")
	}
	return c, nil
}

// byCode is the chair and AI of code, if it is still good.
func (tb *table) byCode(code string) (int, *ai) {
	for c, a := range tb.ais {
		if a.code == code && !tb.expired(a) {
			return c, a
		}
	}
	return 0, nil
}

// sitting says whether the person who holds chair c is sitting in it: the
// owner (and an agent sharing their chair) once their hand has come, until
// they leave it; another chair's AI once its hand has come.
func (tb *table) sitting(c int) bool {
	if a := tb.ais[c]; a != nil && c != tb.you {
		return a.seated != nil && tb.t.Seated(c).Player == a.seated
	}
	return c == tb.you && tb.t.Seated(c).Player == tb.me
}

// aiSeat is chair c's AI as a viewer sees it: the code only for the
// owner, never an AI (one sharing the owner's chair included), and only
// while it waits to be joined.
func (tb *table) aiSeat(c int, owner bool) *aiSeat {
	a := tb.ais[c]
	switch {
	case a == nil || tb.expired(a):
		return nil
	case a.p == nil:
		v := &aiSeat{Status: "invited"}
		if owner {
			v.Code, v.Expires = a.code, int((joinWithin-tb.now().Sub(a.made))/time.Second)
		}
		return v
	case tb.sitting(c):
		return &aiSeat{Status: "seated"}
	}
	return &aiSeat{Status: "joining"}
}

// name is chair c's name as the person in chair you sees it. The owner
// sits as "You", or "You & <agent>" once an agent sharing their chair has
// acted; to anyone else, an AI holding another chair's code or a watcher,
// that is "Host", in a chair they are leaving too, to the end of the hand:
// the table never shows the owner's account. Until the owner sits down in
// a chair, and after they leave it, the bot there goes by its own name.
func (tb *table) name(c, you int) string {
	p := tb.t.Seated(c).Player.(*player)
	switch {
	case p.owner && you != tb.you: // in their chair, or still in the one they are leaving
		return host
	case p == tb.me:
		if a := tb.ais[c]; a != nil && a.acted {
			return "You & " + a.name
		}
	}
	return p.name
}

// host is the owner's chair's name to everyone but the owner.
const host = "Host"

// chair says who holds a chair of the owner's play table, from the next
// hand: {table, owner, chair, to}. to is "me" (the owner sits there,
// leaving any other chair they sat in to a bot), "agent" (a seat code for
// an agent), "both" (the owner sits there, and a seat code lets an agent
// share the chair), "bot" (a bot from the pool, drawn at random) or
// "bot:<name>" (that bot from the pool) or "version" (the coach's version
// given as version, versions.go; only with -snapshots: 404 without).
// Whoever held the chair before
// leaves it at once: an agent's code dies; a move the table waits for from
// them is checked, or folded, and the table plays on; they sit, and see
// their cards, to the end of the hand. The answer is the owner's state.
func (s *server) chair(r *http.Request) (any, error) {
	var q struct {
		Table   string   `json:"table"`
		Owner   string   `json:"owner"`
		Chair   int      `json:"chair"`
		To      string   `json:"to"`
		Version *version `json:"version"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Owner == "" {
		return nil, refuse(http.StatusBadRequest, "only the table's owner can say who holds a chair")
	}
	kind, name, named := strings.Cut(q.To, ":")
	if kind != "me" && kind != "agent" && kind != "both" && kind != "bot" && kind != "version" || named && kind != "bot" {
		return nil, refuse(http.StatusBadRequest, "to must be me, agent, both, bot, bot:<name> or version, not %q", q.To)
	}
	if (kind == "version") != (q.Version != nil) {
		return nil, refuse(http.StatusBadRequest, "a version is given with to version, and only then")
	}
	if kind == "version" && !s.snapshots {
		// A coach's version runs code its caller vouches for (a native
		// build as it is): only the ring service, behind its one caller,
		// seats one.
		return nil, refuse(http.StatusNotFound, "this server seats no coach's version: only one with -snapshots does")
	}
	tb, _, err := s.open(q.Table, q.Owner, "")
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	switch c := q.Chair; {
	case !tb.owned:
		return nil, refuse(http.StatusConflict, "no one plays at this table: it is only watched")
	case tb.t.Done():
		return nil, refuse(http.StatusConflict, "the table has ended")
	case c < 0 || c >= seats:
		return nil, refuse(http.StatusBadRequest, "no chair %d: chairs are 0 to %d", c, seats-1)
	case kind == "bot":
		err = s.toBot(tb, c, name, named)
	case kind == "version":
		err = s.toVersion(tb, c, *q.Version)
	case kind == "me":
		err = s.toMe(tb, c)
	case kind == "agent":
		err = s.toAgent(tb, c)
	default: // both
		if a := tb.ais[c]; c == tb.you && !tb.stood && a != nil && !tb.expired(a) {
			return nil, refuse(http.StatusConflict, "you already share chair %d with an agent", c)
		}
		if c != tb.you || tb.stood {
			err = s.toMe(tb, c)
		}
		if err == nil {
			err = s.toAgent(tb, c)
		}
	}
	if err != nil {
		return nil, err
	}
	tb.left[q.Chair] = ""                           // the owner has seen to it
	if h, _ := tb.t.Hand(); h != nil && !h.Over() { // someone who left may be the one it waits for
		if err := tb.advance(); err != nil {
			return nil, err
		}
	}
	return s.saved(tb, tb.view(tb.you, true)), nil
}

// toBot gives chair c to a bot from the pool: the one named, or one drawn
// at random. The bot is made first: if it can't start, nothing changes.
// A chair given to someone who has not sat down yet, where a bot still
// sits, is simply left to that bot when none is named.
func (s *server) toBot(tb *table, c int, name string, named bool) error {
	if _, person := tb.t.Seated(c).Player.(*player).Bot.(*person); !named && !person && (tb.ais[c] != nil || c == tb.you && !tb.stood) {
		s.leave(tb, c)
		return tb.queue(c, nil)
	}
	var i int
	if named {
		i = slices.IndexFunc(tb.pool, func(e entrant) bool { return e.Name == name })
		if i < 0 {
			names := make([]string, len(tb.pool))
			for k, e := range tb.pool {
				names[k] = e.Name
			}
			return refuse(http.StatusBadRequest, "no bot %q in the pool: %s", name, strings.Join(names, ", "))
		}
	} else {
		i = tb.draw(tb.seed^0x5ea7, tb.swapped, c)
		tb.swapped++
	}
	p, err := tb.seat(i)
	if err != nil {
		return err
	}
	p.drawn = !named
	s.leave(tb, c)
	return tb.queue(c, p)
}

// toMe sits the owner in chair c from the next hand. Owner and an agent
// sharing their chair: the agent leaves. The chair they sat in before, if
// another, goes to a bot from the pool, which is made first: if it can't
// start, nothing changes. A chair they were still arriving in (not sat
// down in yet) keeps the sitter it has. Their own chair, left this hand:
// they sit back down at once.
func (s *server) toMe(tb *table, c int) error {
	switch {
	case c == tb.you && !tb.stood:
		if a := tb.ais[c]; a != nil && !tb.expired(a) {
			s.dropCode(tb, c)
			return nil
		}
		return refuse(http.StatusConflict, "you already sit in chair %d", c)
	case c == tb.you && tb.t.Seated(c).Player == tb.me: // stood up this hand: sit back down
		tb.me.Bot.(*person).gone, tb.stood = false, false
		return tb.queue(c, nil)
	}
	// The chair they leave. One they had not sat down in yet (arriving)
	// keeps the sitter it has: they only leave the queue. One they sat in
	// goes to a bot from the pool. An owner who was watching, in no chair,
	// leaves none.
	switch {
	case tb.you >= 0 && !tb.stood && tb.t.Seated(tb.you).Player != tb.me:
		s.leave(tb, tb.you)
		if err := tb.queue(tb.you, nil); err != nil {
			return err
		}
	case tb.you >= 0 && !tb.stood:
		back, err := tb.seat(tb.draw(tb.seed^0x5ea7, tb.swapped, tb.you))
		if err != nil {
			return err
		}
		back.drawn = true
		tb.swapped++
		s.leave(tb, tb.you)
		if err := tb.queue(tb.you, back); err != nil {
			return err
		}
	}
	s.leave(tb, c)
	tb.me = &player{Bot: &person{}, name: "You", owner: true}
	tb.players = append(tb.players, tb.me)
	tb.you, tb.stood = c, false
	return tb.queue(c, tb.me)
}

// toAgent gives chair c to an agent: a new seat code, which the owner's
// state shows. The owner's own chair, while they sit in it, the agent
// shares with them ("both"). A chair whose code is still good is refused
// (409): give it to someone else first.
func (s *server) toAgent(tb *table, c int) error {
	if a := tb.ais[c]; a != nil && !tb.expired(a) {
		return refuse(http.StatusConflict, "chair %d is already given to an agent: give it to someone else first", c)
	}
	if c == tb.you && tb.stood {
		return refuse(http.StatusConflict, "chair %d is your own: sit down in it first, then share it with your agent", c)
	}
	a := &ai{code: newCode(), made: tb.now()}
	tb.ais[c] = a
	s.mu.Lock()
	s.codes[a.code] = tb.id
	s.mu.Unlock()
	return nil
}

// leave has whoever holds chair c leave it now: an agent's code dies, and
// one that has joined stops moving (its moves are checked, or folded,
// for it to the end of the hand); the owner stands up from it. Who sits
// there next is the caller's to queue.
func (s *server) leave(tb *table, c int) {
	if a := tb.ais[c]; a != nil {
		s.dropCode(tb, c)
		if a.p != nil {
			a.p.gone = true
		}
	}
	if c == tb.you && !tb.stood {
		tb.me.Bot.(*person).gone = true
		tb.stood = true
	}
}

// expire takes away tb's seat codes that were not joined in time, so
// they don't stay in the server's index until the table goes. The caller
// holds tb.mu.
func (s *server) expire(tb *table) {
	for c, a := range tb.ais {
		if tb.expired(a) {
			s.dropCode(tb, c)
		}
	}
}

// dropCode takes chair c's seat code away: it dies at once.
func (s *server) dropCode(tb *table, c int) {
	a := tb.ais[c]
	delete(tb.ais, c)
	s.mu.Lock()
	delete(s.codes, a.code)
	s.mu.Unlock()
}

// queue seats p, new to the table, in chair c at the next hand, in place
// of whoever was queued there before (a bot queued and never seated is
// closed); nil keeps the chair's sitter as it is.
func (tb *table) queue(c int, p *player) error {
	if old := tb.next[c]; old != nil && old != p && tb.t.Seated(c).Player != old {
		if _, person := old.Bot.(*person); !person {
			old.close()
		}
		delete(tb.next, c)
	}
	if p == nil {
		return tb.t.Swap(c, nil)
	}
	if err := tb.t.Swap(c, p); err != nil {
		p.close() // its sandbox never sat down
		return err
	}
	tb.next[c] = p
	return nil
}

// join seats the AI that holds a seat code: {seat, name}. name is what
// the table calls it (control characters dropped, at most maxName
// characters, "AI" if none; a name already at the table gets a number). It
// sits down at the next hand; until then the bot in its chair plays on. An
// agent sharing the owner's chair is there at once. A second join with the
// same code is the state, as the first left it.
func (s *server) join(r *http.Request) (any, error) {
	var q struct {
		Seat string `json:"seat"`
		Name string `json:"name"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Seat == "" {
		return nil, refuse(http.StatusBadRequest, "join needs the seat code")
	}
	tb, err := s.table("", "", q.Seat)
	if err != nil {
		return nil, err
	}
	tb.mu.Lock()
	defer tb.mu.Unlock()
	s.expire(tb)
	c, a := tb.byCode(q.Seat)
	if tb.closed || a == nil {
		return nil, refuse(http.StatusNotFound, "no table for that seat code: it was removed, it expired before it joined, or its table closed")
	}
	tb.used.Store(tb.now().UnixNano())
	if a.p == nil {
		if tb.t.Done() {
			return nil, refuse(http.StatusConflict, "the table has ended")
		}
		if c == tb.you { // the owner's chair, shared
			a.name = tb.claim(cleanName(q.Name))
			a.p, a.seated = tb.me.Bot.(*person), tb.me
		} else {
			p := tb.sit(&person{}, cleanName(q.Name))
			if err := tb.queue(c, p); err != nil {
				return nil, err
			}
			a.p, a.seated, a.name = p.Bot.(*person), p, p.name
		}
		return s.saved(tb, tb.view(c, false)), nil
	}
	return tb.view(c, false), nil
}

// acted marks the agent holding code as having acted at its table: a
// chair it shares with the owner shows its name from then on.
func (tb *table) acted(code string) {
	if _, a := tb.byCode(code); a != nil {
		a.acted = true
	}
}

// cleanName is the name an AI gave itself as the table shows it.
func cleanName(name string) string {
	name = strings.Join(strings.FieldsFunc(name, func(r rune) bool { return unicode.IsSpace(r) || unicode.IsControl(r) }), " ")
	if rs := []rune(name); len(rs) > maxName {
		name = strings.TrimSpace(string(rs[:maxName]))
	}
	if name == "" {
		return "AI"
	}
	return name
}

// reset is a table's Reset stats: the hand it was made after, and each
// chair's numbers then, which a seat's numbers are counted from while the
// same player sits there (From the same); one who sits down later counts
// from sitting down. Stacks, seats and hands go on: only the numbers start
// again.
type reset struct {
	Hand  int            `json:"hand"`
	Bases [seats]numbers `json:"bases"`
}

// numbers is what a chair's player had at a reset: since its hand From.
type numbers struct {
	From   int `json:"from"`
	Hands  int `json:"hands"`
	Net    int `json:"net"`
	Rebuys int `json:"rebuys"`
}

// resetStats is Reset stats, the owner's: {table, owner}. The answer is
// the owner's state, every seat's numbers 0.
func (s *server) resetStats(r *http.Request) (any, error) {
	var q struct {
		Table string `json:"table"`
		Owner string `json:"owner"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Owner == "" {
		return nil, refuse(http.StatusBadRequest, "only the table's owner can reset its numbers")
	}
	tb, _, err := s.open(q.Table, q.Owner, "")
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	if !tb.owned {
		return nil, refuse(http.StatusConflict, "no one plays at this table: it is only watched")
	}
	_, n := tb.t.Hand()
	rs := &reset{Hand: n}
	for c := range seats {
		e := tb.t.Seated(c)
		rs.Bases[c] = numbers{From: e.From, Hands: max(0, e.To-e.From+1), Net: e.Net, Rebuys: e.Rebuys}
	}
	tb.reset = rs
	return s.saved(tb, tb.view(tb.you, true)), nil
}

// counted is chair c's numbers as shown: since the reset, if the player
// there sat down before it.
func (tb *table) counted(c int, e session.Entry) numbers {
	n := numbers{From: e.From, Hands: max(0, e.To-e.From+1), Net: e.Net, Rebuys: e.Rebuys}
	if rs := tb.reset; rs != nil && rs.Bases[c].From == e.From {
		b := rs.Bases[c]
		n.Hands, n.Net, n.Rebuys = n.Hands-b.Hands, n.Net-b.Net, n.Rebuys-b.Rebuys
	}
	return n
}

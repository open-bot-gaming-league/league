package main

import (
	"crypto/rand"
	"encoding/hex"
	"net/http"
	"strings"
	"time"
	"unicode"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// An owner can give the bot chairs of their play table to AIs: each gets a
// seat code, which the owner passes to an agent. The code is the agent's
// whole authority, standing in for the owner in state, next and act (as
// `seat`), and for its own chair only: it moves only for that chair, sees
// only that chair's cards, and reaches nothing but this table. An agent
// joins with it (api/join) and sits down at the next hand with a buy-in;
// the bot there plays out the hand in progress. A code not joined within
// joinWithin dies; a joined one lasts as long as its table, or until the
// owner removes the AI (api/unseat), when a bot from the pool takes the
// chair at the next hand.

// joinWithin is how long a seat code waits to be joined.
const joinWithin = time.Hour

// maxName is the most characters of a name an AI gives itself.
const maxName = 24

// ai is a chair given to an AI.
type ai struct {
	code   string
	made   time.Time
	p      *person // nil until it joins
	seated *player // its seat at the table, once it joins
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
// owner in theirs, until a bot sits down there after they stand up; an AI
// once its hand has come.
func (tb *table) sitting(c int) bool {
	if a := tb.ais[c]; a != nil {
		return a.seated != nil && tb.t.Seated(c).Player == a.seated
	}
	return c == tb.you && tb.t.Seated(c).Player == tb.me
}

// aiSeat is chair c's AI as the person in chair you sees it: the code
// only for the owner, and only while it waits to be joined.
func (tb *table) aiSeat(c, you int) *aiSeat {
	a := tb.ais[c]
	switch {
	case a == nil || tb.expired(a):
		return nil
	case a.p == nil:
		v := &aiSeat{Status: "invited"}
		if you == tb.you {
			v.Code, v.Expires = a.code, int((joinWithin-tb.now().Sub(a.made))/time.Second)
		}
		return v
	case tb.sitting(c):
		return &aiSeat{Status: "seated"}
	}
	return &aiSeat{Status: "joining"}
}

// name is chair c's name as the person in chair you sees it. The owner
// sits as "You"; to anyone else, an AI holding a seat code or a watcher,
// that chair is "Host": the table never shows the owner's account. Once
// the owner has stood up, the bot in their chair goes by its own name.
func (tb *table) name(c, you int) string {
	if c == tb.you && you != tb.you && tb.sitting(c) {
		return host
	}
	return tb.t.Seated(c).Player.(*player).name
}

// host is the owner's chair's name to everyone but the owner.
const host = "Host"

// owned opens the owner's play table for a change only they may make,
// and checks chair is one of its bot chairs. The caller unlocks it.
func (s *server) owned(id, owner string, chair int) (*table, error) {
	if owner == "" {
		return nil, refuse(http.StatusBadRequest, "only the table's owner can do this")
	}
	tb, you, err := s.open(id, owner, "")
	if err != nil {
		return nil, err
	}
	switch {
	case you < 0:
		err = refuse(http.StatusConflict, "no one plays at this table: it is only watched")
	case tb.t.Done():
		err = refuse(http.StatusConflict, "the table has ended")
	case chair < 0 || chair >= seats || chair == you:
		err = refuse(http.StatusBadRequest, "chair %d is not one of the table's bot chairs", chair)
	}
	if err != nil {
		tb.mu.Unlock()
		return nil, err
	}
	return tb, nil
}

// invite gives a bot chair of the owner's play table to an AI:
// {table, owner, chair}. The answer is the owner's state, where the chair's
// ai has the code. A chair already given is refused (409): remove it first.
func (s *server) invite(r *http.Request) (any, error) {
	var q struct {
		Table string `json:"table"`
		Owner string `json:"owner"`
		Chair int    `json:"chair"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	tb, err := s.owned(q.Table, q.Owner, q.Chair)
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	if a := tb.ais[q.Chair]; a != nil && !tb.expired(a) {
		return nil, refuse(http.StatusConflict, "chair %d is already given to an AI: remove it first", q.Chair)
	}
	a := &ai{code: newCode(), made: tb.now()}
	tb.ais[q.Chair] = a
	s.mu.Lock()
	s.codes[a.code] = tb.id
	s.mu.Unlock()
	return tb.view(tb.you), nil
}

// join seats the AI that holds a seat code: {seat, name}. name is what
// the table calls it (control characters dropped, at most maxName
// characters, "AI" if none; a name already at the table gets a number). It
// sits down at the next hand; until then the bot in its chair plays on. A
// second join with the same code is the state, as the first left it.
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
	c, a := tb.byCode(q.Seat)
	if tb.closed || a == nil {
		return nil, refuse(http.StatusNotFound, "no table for that seat code: it was removed, it expired before it joined, or its table closed")
	}
	tb.used.Store(tb.now().UnixNano())
	if a.p == nil {
		if tb.t.Done() {
			return nil, refuse(http.StatusConflict, "the table has ended")
		}
		a.p = &person{}
		a.seated = tb.sit(a.p, cleanName(q.Name))
		if err := tb.t.Swap(c, a.seated); err != nil {
			return nil, err
		}
	}
	return tb.view(c), nil
}

// fromPool seats a bot from the pool in chair c from the next hand, in
// place of an AI taken back.
func (tb *table) fromPool(c int) error {
	tb.swapped++
	p, err := tb.seat(tb.pool[session.Draw(tb.seed^0x5ea7, tb.swapped, len(tb.pool))])
	if err != nil {
		return err
	}
	if err := tb.t.Swap(c, p); err != nil {
		p.close() // its sandbox never sat down
		return err
	}
	return nil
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

// unseat takes a chair back from its AI: {table, owner, chair}. Its code
// dies at once. An AI that has joined stands up at the next hand and a bot
// from the pool sits down; a move the table waits for from it now is
// checked, or folded, for it, and the table plays on.
func (s *server) unseat(r *http.Request) (any, error) {
	var q struct {
		Table string `json:"table"`
		Owner string `json:"owner"`
		Chair int    `json:"chair"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	tb, err := s.owned(q.Table, q.Owner, q.Chair)
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	a := tb.ais[q.Chair]
	if a == nil {
		return nil, refuse(http.StatusConflict, "chair %d is not given to an AI", q.Chair)
	}
	sitting := tb.sitting(q.Chair)
	delete(tb.ais, q.Chair)
	s.mu.Lock()
	delete(s.codes, a.code)
	s.mu.Unlock()
	switch {
	case a.p == nil: // invited only: nothing sat down
	case !sitting:
		// Joined, waiting for the next hand. A bot in the chair stays; an
		// earlier AI taken back, still in the chair until then, does not:
		// the pool bot queued for it when it was taken back sits down.
		if _, earlier := tb.t.Seated(q.Chair).Player.(*player).Bot.(*person); earlier {
			if err := tb.fromPool(q.Chair); err != nil {
				return nil, err
			}
		} else if err := tb.t.Swap(q.Chair, nil); err != nil {
			return nil, err
		}
	default:
		a.p.gone = true
		if err := tb.fromPool(q.Chair); err != nil {
			return nil, err
		}
		if h, _ := tb.t.Hand(); h != nil && !h.Over() {
			if err := tb.advance(); err != nil {
				return nil, err
			}
		}
	}
	return tb.view(tb.you), nil
}

package main

import (
	"encoding/hex"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// snapshot is a table as a server with -snapshots answers it, for its
// caller to keep and give back to api/restore, on this server or another
// with the same pool: the session table's own (session.Snapshot) and
// who holds each chair, who is queued for one and the seat codes, by
// name. Bots come back fresh, with no memory of the table (session.Resume).
// It holds the seed, which shows every card to come, and the seat codes:
// its caller keeps it to itself.
type snapshot struct {
	// Seq counts the snapshots the table has emitted: each answer that
	// changed it carries the next. From is the Seq of the table the change
	// started from, so a caller can keep only a change made to the table it
	// kept (compare and set) and refuse one from a copy that fell behind.
	Seq  int64 `json:"seq"`
	From int64 `json:"from"`
	// Copy names this server's copy of the table, made new as the table
	// opened or was restored here, and Base is the Seq it began at (0 for a
	// new table). Two servers may each hold a copy of one table (a restore
	// on another server, the first still holding its own): a caller keeps a
	// change of the copy it kept (a Seq past the kept one), or of a copy
	// made from exactly the table it kept (From == Base == the kept Seq),
	// and refuses any other, so a copy that fell behind never overwrites a
	// newer one, however many changes it makes after.
	Copy    string           `json:"copy"`
	Base    int64            `json:"base"`
	Table   string           `json:"table"`
	Owner   string           `json:"owner,omitempty"`
	Owned   bool             `json:"owned,omitempty"`
	You     int              `json:"you"`             // the owner's chair, or -1
	Stood   bool             `json:"stood,omitempty"` // the owner sits in no chair: a bot holds chair you
	Me      int              `json:"me"`              // the owner's seat, in Players, or -1 if they never sat
	Swapped int              `json:"swapped"`         // the random draws for chairs so far (draw's k)
	Names   []string         `json:"names"`           // every name taken at the table, in the order taken
	Players []seatedPlayer   `json:"players"`         // each one the table holds: in a chair, queued, the owner's seat
	Chairs  []int            `json:"chairs"`          // each chair's player, in Players
	Next    []queued         `json:"next,omitempty"`  // who sits down in a chair at the next hand
	AIs     []aiSnapshot     `json:"ais,omitempty"`   // the chairs given to AIs
	Reset   *reset           `json:"reset,omitempty"` // the owner's last Reset stats (seats.go)
	Log     []logLine        `json:"log,omitempty"`   // the hand log's last lines (tablelog.go)
	Left    []string         `json:"left,omitempty"`  // each chair's notice, by chair; absent if none
	Session session.Snapshot `json:"session"`
}

// seatedPlayer is a player at the table: a bot from the pool, by its name
// there, a coach's version (versions.go), or a person (the owner, or an AI
// that has joined).
type seatedPlayer struct {
	Name    string   `json:"name"`              // as the table shows it
	Bot     string   `json:"bot,omitempty"`     // the pool bot's name; none for a person
	Version *version `json:"version,omitempty"` // the coach's version, without its files
	Owner   bool     `json:"owner,omitempty"`   // the owner's seat
	Gone    bool     `json:"gone,omitempty"`    // a person who has left: their moves are checked or folded for them
	Drawn   bool     `json:"drawn,omitempty"`   // queued by a random draw (settle may draw again)
}

// queued is a player queued for a chair.
type queued struct {
	Chair  int `json:"chair"`
	Player int `json:"player"`
}

// aiSnapshot is a chair given to an AI: its seat code, when it was made,
// and once it has joined, its seat (in Players) and name.
type aiSnapshot struct {
	Chair  int    `json:"chair"`
	Code   string `json:"code"`
	Made   int64  `json:"made"` // unix nanoseconds
	Seat   int    `json:"seat"` // -1 until it joins
	Name   string `json:"name,omitempty"`
	Acted  bool   `json:"acted,omitempty"`
	Joined bool   `json:"joined,omitempty"`
}

// saved is st with the table's snapshot, on a server with -snapshots:
// for an answer that changed the table. The caller holds tb.mu.
func (s *server) saved(tb *table, st state) state {
	if !s.snapshots {
		return st
	}
	snap, err := tb.snapshot()
	if err != nil { // only a generator that cannot marshal: the answer goes without, and the caller keeps the last
		tb.log.Error("table snapshot", "table", tb.id, "error", err.Error())
		return st
	}
	st.Snapshot = &snap
	return st
}

// snapshot is the table as it is now, the next of its snapshots. The
// caller holds tb.mu.
func (tb *table) snapshot() (snapshot, error) {
	ss, err := tb.t.Snapshot()
	if err != nil {
		return snapshot{}, err
	}
	s := snapshot{From: tb.seq, Seq: tb.seq + 1, Copy: tb.copy, Base: tb.copyAt, Table: tb.id, Owner: tb.owner, Owned: tb.owned, You: tb.you, Stood: tb.stood,
		Me: -1, Swapped: tb.swapped, Chairs: make([]int, seats), Reset: tb.reset, Log: slices.Clone(tb.lines), Session: ss}
	if tb.left != [seats]string{} {
		s.Left = append([]string(nil), tb.left[:]...) // a copy: the answer is encoded after tb.mu is let go
	}
	index := map[*player]int{}
	add := func(p *player) int {
		if i, ok := index[p]; ok {
			return i
		}
		sp := seatedPlayer{Name: p.name, Owner: p.owner, Drawn: p.drawn, Version: p.version}
		switch {
		case p.pooled > 0:
			sp.Bot = tb.pool[p.pooled-1].Name
		case p.version == nil:
			sp.Gone = p.Bot.(*person).gone
		}
		index[p] = len(s.Players)
		s.Players = append(s.Players, sp)
		return index[p]
	}
	for c := range seats {
		s.Chairs[c] = add(tb.t.Seated(c).Player.(*player))
	}
	for c := range seats {
		if p := tb.next[c]; p != nil && !p.closed && tb.t.Seated(c).Player != p {
			s.Next = append(s.Next, queued{Chair: c, Player: add(p)})
		}
	}
	if tb.me != nil {
		s.Me = add(tb.me)
	}
	for c := range seats {
		a := tb.ais[c]
		if a == nil || tb.expired(a) {
			continue
		}
		as := aiSnapshot{Chair: c, Code: a.code, Made: a.made.UnixNano(), Seat: -1, Name: a.name, Acted: a.acted, Joined: a.p != nil}
		if a.seated != nil {
			as.Seat = add(a.seated)
		}
		s.AIs = append(s.AIs, as)
	}
	// The names kept are those still in use: the owner's two (claimed as an
	// owned table opens), every player the snapshot seats or queues, and
	// each AI's. A name no one holds any more is free again, here and in the
	// table restored from this snapshot alike, so the list stays within what
	// a table can seat (maxNames) however many changes it has seen.
	in := map[string]bool{}
	if tb.owned {
		in[strings.ToLower("You")], in[strings.ToLower(host)] = true, true
	}
	for _, sp := range s.Players {
		in[strings.ToLower(sp.Name)] = true
	}
	for _, a := range s.AIs {
		if a.Name != "" {
			in[strings.ToLower(a.Name)] = true
		}
	}
	tb.names = in
	for n := range in {
		s.Names = append(s.Names, n)
	}
	slices.Sort(s.Names)
	tb.seq++
	return s, nil
}

// maxNames is the most names a snapshot keeps (snapshot): the owner's two,
// a player in each chair and one queued for each, the owner's own seat,
// and an AI's name for each chair. The site refuses a snapshot with more
// than 64 (mcp/live_tables.py _NAMES), far above this.
const maxNames = 2 + 2*seats + 1 + seats

// maxRestore is the most bytes an api/restore may have: a snapshot (its
// caller keeps none over 64 KiB) and its versions' signed URLs, one for
// each file, a few hundred bytes each.
const maxRestore = 1 << 20

// restore opens the table a snapshot was taken of: {snapshot, versions},
// as an answer of this server or another with the same pool gave it, with
// versions giving where the files are of each coach's version the
// snapshot seats (versions.go: the snapshot names them without). The table
// keeps its id, its owner and its seat codes; its bots start fresh, and
// so does its list of pool bots that failed to load (draw): that list is
// about the server it was made on, and here they may load. It answers at
// once: its versions load apart, each chair showing it loading, and no
// hand is played on until they have (waitsToLoad). A table this server
// still has is refused (409): its own is newer than any copy; one it has
// no room for is refused busy (503). The answer is the owner's state, with
// no snapshot: restoring changes nothing a caller keeps. A server without
// -snapshots answers 404.
func (s *server) restore(r *http.Request) (any, error) {
	if !s.snapshots {
		return nil, refuse(http.StatusNotFound, "this server keeps no snapshots: it restores none (-snapshots)")
	}
	var q struct {
		Snapshot *snapshot `json:"snapshot"`
		Versions []version `json:"versions"`
	}
	if err := bodyWithin(r, &q, maxRestore); err != nil {
		return nil, err
	}
	sn := q.Snapshot
	if sn == nil {
		return nil, refuse(http.StatusBadRequest, "restore needs the snapshot")
	}
	if err := s.check(sn); err != nil {
		return nil, refuse(http.StatusBadRequest, "not a snapshot of a table here: %v", err)
	}
	files, err := versionsFor(sn, q.Versions)
	if err != nil {
		return nil, refuse(http.StatusBadRequest, "%v", err)
	}
	if !s.reserve(sn) {
		return nil, refuse(http.StatusConflict, "table %q is open here already, or being restored", sn.Table)
	}
	ok := false
	defer func() { s.release(sn, ok) }()
	owner := ""
	if sn.Owned {
		owner = sn.Owner
	}
	if err := s.admit(owner); err != nil {
		return nil, err
	}
	defer func() {
		if !ok {
			s.unadmit()
		}
	}()
	tb := &table{id: sn.Table, owner: sn.Owner, owned: sn.Owned, seed: sn.Session.Seed, you: sn.You, stood: sn.Stood,
		names: map[string]bool{}, log: s.log, logged: map[int]bool{}, ais: map[int]*ai{}, next: map[int]*player{},
		now: s.now, pool: s.pool, unloaded: map[int]bool{}, swapped: sn.Swapped, seq: sn.Seq,
		copy: newCopy(), copyAt: sn.Seq, reset: sn.Reset, lines: sn.Log, logged0: sn.Session.Hands}
	copy(tb.left[:], sn.Left)
	if err := s.holdChairs(tb); err != nil {
		return nil, err
	}
	ps := make([]*player, len(sn.Players))
	var loads []*player
	var loadVs []version
	queuedAt := map[int]bool{} // players queued for a chair: they wait beside its sitter
	for _, nq := range sn.Next {
		queuedAt[nq.Player] = true
	}
	for i, sp := range sn.Players {
		var p *player
		var err error
		switch {
		case sp.person():
			p = &player{Bot: &person{gone: sp.Gone}, name: sp.Name, owner: sp.Owner}
			tb.players = append(tb.players, p)
		case sp.Version != nil:
			v := *sp.Version
			v.Files = files[i]
			if p, err = tb.pending(v, !queuedAt[i]); err == nil {
				loads, loadVs = append(loads, p), append(loadVs, v)
			}
		default:
			k := slices.IndexFunc(s.pool, func(e entrant) bool { return e.Name == sp.Bot })
			if queuedAt[i] {
				p, err = tb.seat(k)
			} else {
				p, err = tb.fill(k)
			}
		}
		if err != nil {
			tb.close()
			return nil, err
		}
		p.name, p.drawn = sp.Name, sp.Drawn // its name as it was: seat took a fresh one
		ps[i] = p
	}
	tb.names = map[string]bool{} // as they were: seat took fresh names for the bots
	for _, n := range sn.Names {
		tb.names[n] = true
	}
	if sn.Me >= 0 {
		tb.me = ps[sn.Me]
	}
	chairs := make([]sdk.Bot, seats)
	for c, i := range sn.Chairs {
		chairs[c] = ps[i]
	}
	t, err := session.Resume(tb.config(chairs, s.hands), sn.Session)
	if err != nil {
		tb.close()
		return nil, refuse(http.StatusBadRequest, "not a snapshot of a table here: %v", err)
	}
	tb.t = t
	for _, nq := range sn.Next {
		p := ps[nq.Player]
		if err := tb.t.Swap(nq.Chair, p); err != nil {
			tb.close()
			return nil, refuse(http.StatusBadRequest, "not a snapshot of a table here: %v", err)
		}
		tb.next[nq.Chair] = p
	}
	for _, as := range sn.AIs {
		a := &ai{code: as.Code, made: time.Unix(0, as.Made), name: as.Name, acted: as.Acted}
		if as.Joined {
			a.seated = ps[as.Seat]
			a.p = a.seated.Bot.(*person)
		}
		tb.ais[as.Chair] = a
	}
	if _, waits := tb.t.Waiting(); waits {
		tb.since = s.now()
	}
	tb.used.Store(s.now().UnixNano())
	st := tb.view(tb.you, true) // before add: from then on another request can find it
	if len(loads) > 0 {         // before add too: a table closed from then on finds its loads started
		tb.mu.Lock()
		s.load(tb, loads, loadVs)
		tb.mu.Unlock()
	}
	s.add(tb) // its seat codes were reserved: they find it from here on
	ok = true
	return st, nil
}

// dropTable lets go of a table on this server: {table, copy, owner} or
// {table, copy, seat}, named as for next. Its caller keeps every table
// (-snapshots); it drops this server's copy when a change made to it was
// not kept (another copy of the table moved on first, or the snapshot was
// refused): the next request finds no table here, and the caller restores
// the one it kept. copy is the snapshot's Copy, the copy the change was
// made to: only that copy goes, so a request that reached another server
// (affinity is best effort) never drops a copy that was kept. A table this
// server does not have (or not for that owner or seat, or not that copy)
// is no error: {dropped: false}. A server without -snapshots answers 404.
func (s *server) dropTable(r *http.Request) (any, error) {
	if !s.snapshots {
		return nil, refuse(http.StatusNotFound, "this server keeps no snapshots: it drops no copies (-snapshots)")
	}
	var q struct {
		Table string `json:"table"`
		Copy  string `json:"copy"`
		Owner string `json:"owner"`
		Seat  string `json:"seat"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Table == "" || q.Copy == "" {
		return nil, refuse(http.StatusBadRequest, "drop names the table and its copy")
	}
	type dropped struct {
		Dropped bool `json:"dropped"`
	}
	tb, err := s.table(q.Table, q.Owner, q.Seat)
	var ae apiError
	if errors.As(err, &ae) && ae.status == http.StatusNotFound {
		return dropped{false}, nil
	}
	if err != nil {
		return nil, err
	}
	s.mu.Lock()
	here := s.tables[tb.id] == tb && tb.copy == q.Copy // copy is set as the table is made, never after
	if here {
		s.drop(tb)
	}
	s.mu.Unlock()
	if here {
		go evict(tb) // closing waits for any hand it is playing: the answer doesn't
	}
	return dropped{here}, nil
}

// give hands a table to another owner: {table, owner, to}, named as for
// next by its owner, becomes to's play table, where it is, as it is: its
// seats, stacks and numbers, its chairs and seat codes. Its caller keeps
// every table (-snapshots), and gives one when someone who played at a
// table without an account signs in: the table goes on as the account's.
// A table that to already had here is let go. The answer is to's state
// with the table's snapshot. A server without -snapshots answers 404.
func (s *server) give(r *http.Request) (any, error) {
	if !s.snapshots {
		return nil, refuse(http.StatusNotFound, "this server keeps no snapshots: it gives no tables (-snapshots)")
	}
	var q struct {
		Table string `json:"table"`
		Owner string `json:"owner"`
		To    string `json:"to"`
		// Replace: the table takes the place of one the receiver has here;
		// without it, a receiver with a table here is refused (409).
		Replace bool `json:"replace"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Owner == "" || q.To == "" || q.To == q.Owner {
		return nil, refuse(http.StatusBadRequest, "give names the table's owner and another to give it to")
	}
	tb, _, err := s.open(q.Table, q.Owner, "")
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	if !tb.owned {
		return nil, refuse(http.StatusConflict, "no one plays at this table: it is only watched")
	}
	// tb.mu first, then s.mu, as open and expire take them: tb.owner is
	// read under either.
	s.mu.Lock()
	if s.tables[tb.id] != tb || tb.owner != q.Owner {
		s.mu.Unlock()
		return nil, refuse(http.StatusNotFound, "no such table")
	}
	var gone []*table
	if last := s.tables[s.mine[q.To]]; last != nil && !q.Replace {
		s.mu.Unlock()
		return nil, refuse(http.StatusConflict, "the receiver has a table here: give it with replace to take its place")
	} else if last != nil {
		s.drop(last)
		gone = append(gone, last)
	}
	delete(s.mine, q.Owner)
	s.mine[q.To] = tb.id
	tb.owner = q.To
	s.mu.Unlock()
	evictAll(gone)
	return s.saved(tb, tb.view(tb.you, true)), nil
}

// versionsFor is where the files are of each version sn seats, by its
// index in sn.Players, from vs: the version with the same module and data
// (and name), with its files. A version sn seats that vs does not give is
// refused, and so is one of vs that sn does not seat.
func versionsFor(sn *snapshot, vs []version) (map[int]*versionFiles, error) {
	files := map[int]*versionFiles{}
	used := make([]bool, len(vs))
	for i, sp := range sn.Players {
		if sp.Version == nil {
			continue
		}
		k := slices.IndexFunc(vs, func(v version) bool {
			return v.Name == sp.Version.Name && v.Module == sp.Version.Module && v.Data == sp.Version.Data && v.Peak == sp.Version.Peak
		})
		if k < 0 {
			return nil, fmt.Errorf("the snapshot seats version %q (module %.12s), and the restore does not say where its files are", sp.Version.Name, sp.Version.Module)
		}
		if err := vs[k].valid(true); err != nil {
			return nil, err
		}
		files[i], used[k] = vs[k].Files, true
	}
	for k, u := range used {
		if !u {
			return nil, fmt.Errorf("version %q is given, and the snapshot does not seat it", vs[k].Name)
		}
	}
	return files, nil
}

// reserve claims sn's table id and seat codes for a restore, unless the
// server has the table or a code already, or another restore has claimed
// them: two restores of one snapshot can't both open it. A code reserved
// names the table before the table is added, and finds no table (404)
// until then.
func (s *server) reserve(sn *snapshot) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.tables[sn.Table] != nil || s.restoring[sn.Table] {
		return false
	}
	for _, a := range sn.AIs {
		if s.codes[a.Code] != "" {
			return false
		}
	}
	s.restoring[sn.Table] = true
	for _, a := range sn.AIs {
		s.codes[a.Code] = sn.Table
	}
	return true
}

// release ends sn's restore: a restore that failed gives its seat codes
// back.
func (s *server) release(sn *snapshot, opened bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	delete(s.restoring, sn.Table)
	if !opened {
		for _, a := range sn.AIs {
			if s.codes[a.Code] == sn.Table {
				delete(s.codes, a.Code)
			}
		}
	}
}

// check refuses a snapshot whose parts don't fit together or name what
// this server doesn't have; session.Resume checks the session table's.
func (s *server) check(sn *snapshot) error {
	if b, err := hex.DecodeString(sn.Table); err != nil || len(b) != 8 {
		return fmt.Errorf("table id %q", sn.Table)
	}
	n := len(sn.Players)
	in := func(i int) bool { return i >= 0 && i < n }
	switch {
	case !sn.Owned && (sn.Owner != "" || sn.You != -1 || sn.Me != -1 || len(sn.AIs) > 0 || len(sn.Next) > 0 || sn.Reset != nil):
		return fmt.Errorf("a table only watched, with owner %q, chair %d, AIs, seat changes or a reset", sn.Owner, sn.You)
	case len(sn.Log) > maxLog || len(sn.Left) != 0 && len(sn.Left) != seats:
		return fmt.Errorf("%d log lines, %d chair notices", len(sn.Log), len(sn.Left))
	case !notesFit(sn) || logBytes(sn.Log) > maxLogBytes:
		return fmt.Errorf("a note or a chair notice of more than %d bytes, or a log of more than %d", maxNote, maxLogBytes)
	case sn.Reset != nil && (sn.Reset.Hand < 0 || sn.Reset.Hand > sn.Session.Hands+1):
		return fmt.Errorf("a reset after hand %d of %d", sn.Reset.Hand, sn.Session.Hands)
	case len(sn.Chairs) != seats:
		return fmt.Errorf("%d chairs", len(sn.Chairs))
	case sn.You < -1 || sn.You >= seats || sn.Me != -1 && !in(sn.Me) || (sn.You >= 0) != (sn.Me >= 0):
		return fmt.Errorf("the owner's chair %d and seat %d", sn.You, sn.Me)
	case sn.Seq < 0 || sn.Swapped < 0:
		return fmt.Errorf("seq %d, swapped %d", sn.Seq, sn.Swapped)
	}
	if sn.Me >= 0 && (!sn.Players[sn.Me].person() || !sn.Players[sn.Me].Owner) {
		return fmt.Errorf("the owner's seat %d is not theirs", sn.Me)
	}
	for i, sp := range sn.Players {
		if sp.Bot != "" && (sp.Owner || sp.Gone || sp.Version != nil || !slices.ContainsFunc(s.pool, func(e entrant) bool { return e.Name == sp.Bot })) {
			return fmt.Errorf("player %d: bot %q", i, sp.Bot)
		}
		if v := sp.Version; v != nil {
			if err := v.valid(false); err != nil || sp.Owner || sp.Gone {
				return fmt.Errorf("player %d: version %q (%v)", i, v.Name, err)
			}
		}
		if sp.Name == "" || !sn.taken(sp.Name) {
			return fmt.Errorf("player %d: %q", i, sp.Name)
		}
	}
	seen := map[int]bool{}
	for c, i := range sn.Chairs {
		if !in(i) || seen[i] {
			return fmt.Errorf("chair %d's player %d", c, i)
		}
		seen[i] = true
	}
	queuedFor := map[int]bool{}
	for _, nq := range sn.Next {
		if nq.Chair < 0 || nq.Chair >= seats || queuedFor[nq.Chair] || !in(nq.Player) || seen[nq.Player] {
			return fmt.Errorf("a player queued for chair %d", nq.Chair)
		}
		queuedFor[nq.Chair], seen[nq.Player] = true, true
	}
	aiFor := map[int]bool{}
	for _, a := range sn.AIs {
		code, ok := strings.CutPrefix(a.Code, "seat_")
		if b, err := hex.DecodeString(code); !ok || err != nil || len(b) != 16 {
			return fmt.Errorf("chair %d's seat code", a.Chair)
		}
		if a.Chair < 0 || a.Chair >= seats || aiFor[a.Chair] || a.Joined != (a.Seat >= 0) || a.Seat >= 0 && (!in(a.Seat) || !sn.Players[a.Seat].person()) {
			return fmt.Errorf("the AI of chair %d", a.Chair)
		}
		aiFor[a.Chair] = true
	}
	return sn.people()
}

// people checks where the table's people sit (players with no bot: the
// owner's seat, the AIs that joined, and anyone leaving), as only the
// table's own moves can put them:
//   - the owner's seat sits in chair you or is queued for it, unless they
//     stood up; then it sits nowhere but chair you, to the end of the
//     hand, and has left (gone). Gone, the owner's seat has stood up.
//   - a joined AI's seat is the owner's when its chair is theirs (an agent
//     sharing it); else a person who sits in its chair or is queued for it,
//     and the seat of that AI alone.
//   - anyone else with no bot is leaving: gone, and still in a chair to the
//     end of the hand. An owner's seat from before they moved chairs is one.
func (sn *snapshot) people() error {
	chairOf, queuedAt := map[int]int{}, map[int]int{}
	for c, i := range sn.Chairs {
		chairOf[i] = c
	}
	for _, nq := range sn.Next {
		queuedAt[nq.Player] = nq.Chair
	}
	at := func(i, c int) bool { // i sits in chair c or is queued for it
		ch, in := chairOf[i]
		q, queued := queuedAt[i]
		return in && ch == c || queued && q == c
	}
	if sn.Me >= 0 {
		me := sn.Players[sn.Me]
		_, seated := chairOf[sn.Me]
		_, queued := queuedAt[sn.Me]
		switch {
		case me.Gone != sn.Stood:
			return fmt.Errorf("the owner's seat gone %v, stood %v", me.Gone, sn.Stood)
		case sn.Stood && (queued || seated && chairOf[sn.Me] != sn.You):
			return fmt.Errorf("the owner stood up, and their seat is still at the table beyond chair %d", sn.You)
		case !sn.Stood && !at(sn.Me, sn.You):
			return fmt.Errorf("the owner's seat neither in chair %d nor queued for it", sn.You)
		}
	}
	aiSeat := map[int]bool{}
	for _, a := range sn.AIs {
		switch {
		case a.Seat < 0:
		case (a.Seat == sn.Me) != (a.Chair == sn.You):
			return fmt.Errorf("the AI of chair %d sits as the owner's seat, or the owner's chair's AI does not", a.Chair)
		case a.Seat != sn.Me && (aiSeat[a.Seat] || sn.Players[a.Seat].Gone || !at(a.Seat, a.Chair)):
			return fmt.Errorf("the AI of chair %d: its seat %d is not in its chair", a.Chair, a.Seat)
		}
		aiSeat[a.Seat] = true
	}
	for i, sp := range sn.Players {
		if !sp.person() || i == sn.Me || aiSeat[i] {
			continue
		}
		if _, in := chairOf[i]; !sp.Gone || !in {
			return fmt.Errorf("player %d: a person who is no one's seat, and not leaving a chair", i)
		}
	}
	return nil
}

// person says whether sp is a person: neither a bot from the pool nor a
// coach's version.
func (sp seatedPlayer) person() bool { return sp.Bot == "" && sp.Version == nil }

// taken says whether name is among the table's names.
func (sn *snapshot) taken(name string) bool { return slices.Contains(sn.Names, strings.ToLower(name)) }

// notesFit says whether every note and chair notice in sn is at most
// maxNote bytes, as note writes them.
func notesFit(sn *snapshot) bool {
	for _, l := range sn.Log {
		if len(l.Note) > maxNote {
			return false
		}
	}
	for _, l := range sn.Left {
		if len(l) > maxNote {
			return false
		}
	}
	return true
}

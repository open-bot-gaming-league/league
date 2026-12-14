package main

import (
	"encoding/json"
	"fmt"
	"unicode/utf8"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// maxLog is how many lines of its hand log a table keeps, and its snapshot
// with it, so the page shows them again after a reload or a restore.
const maxLog = 60

// logLine is one line of a table's hand log: a hand's winners and board,
// or a note (a seat that stopped, and why).
type logLine struct {
	Hand  int      `json:"hand"`
	Board []string `json:"board,omitempty"`
	Wins  []win    `json:"wins,omitempty"`
	Note  string   `json:"note,omitempty"`
}

// win is what a seat took from a hand's pots (a bet no one called, back to
// it, not counted), with what it held at a showdown it was still in.
type win struct {
	Name  string   `json:"name"`
	Owner bool     `json:"owner,omitempty"` // the owner's seat: "Host" to anyone else
	Got   int      `json:"got"`
	Holds string   `json:"holds,omitempty"`
	Cards []string `json:"cards,omitempty"` // shown at the showdown, so anyone's to see
}

// logHand adds the hand just over to the log, once. The caller holds tb.mu.
func (tb *table) logHand() {
	h, n := tb.t.Hand()
	if h == nil || !h.Over() || n <= tb.logged0 {
		return
	}
	tb.logged0 = n
	line := logLine{Hand: n, Board: session.Cards(h.Board())}
	_, ret := session.Pots(h)
	for c, got := range h.Won() {
		if ret != nil && ret.Seat == c {
			got -= ret.Amount
		}
		if got <= 0 {
			continue
		}
		p := tb.t.Seated(c).Player.(*player)
		w := win{Name: p.name, Owner: p.owner, Got: got}
		if h.Showdown() && !h.Seats[c].Folded {
			w.Holds, w.Cards = h.HandName(c), session.Cards(h.Seats[c].Hole[:])
		}
		line.Wins = append(line.Wins, w)
	}
	tb.addLine(line)
}

// maxNote is how long a note may be, in bytes (UTF-8), the bot's name and
// its fault's detail with it: longer is cut. maxLogBytes is how much of
// its encoded JSON the hand log may take: the oldest lines go first. With
// six chair notices of at most maxNote, a snapshot stays well inside the
// site's bound on what it keeps (mcp/live_tables.py MAX_SNAPSHOT, 64 KiB,
// as UTF-8 JSON). The operators' log line keeps the whole fault (report).
const (
	maxNote     = 600
	maxLogBytes = 16 << 10
)

// note adds a note to the log, and as chair c's notice until its owner
// next says who holds it, cut to maxNote. The caller holds tb.mu.
func (tb *table) note(hand, c int, format string, args ...any) {
	text := cut(fmt.Sprintf(format, args...), maxNote)
	tb.addLine(logLine{Hand: hand, Note: text})
	if c >= 0 && c < seats {
		tb.left[c] = text
	}
}

// addLine adds l to the log, keeping the newest maxLog lines that fit in
// maxLogBytes. The caller holds tb.mu.
func (tb *table) addLine(l logLine) {
	lines := append(tb.lines, l)
	for len(lines) > maxLog || logBytes(lines) > maxLogBytes {
		lines = lines[1:]
	}
	tb.lines = append([]logLine(nil), lines...)
}

// logBytes is the length of lines encoded as JSON.
func logBytes(lines []logLine) int {
	b, err := json.Marshal(lines)
	if err != nil {
		panic(err) // strings and numbers only
	}
	return len(b)
}

// logFor is the log as the caller sees it: the owner's seat is "Host" to
// anyone but the owner.
func (tb *table) logFor(owner bool) []logLine {
	out := make([]logLine, len(tb.lines))
	for i, l := range tb.lines {
		out[i] = l
		if !owner && len(l.Wins) > 0 {
			out[i].Wins = append([]win(nil), l.Wins...)
			for j := range out[i].Wins {
				if out[i].Wins[j].Owner {
					out[i].Wins[j].Name = host
				}
			}
		}
	}
	return out
}

// cut is s, at most n bytes: if longer, as much of it as fits whole
// characters with an ellipsis.
func cut(s string, n int) string {
	if len(s) <= n {
		return s
	}
	const more = "\u2026"
	end := n - len(more)
	for end > 0 && !utf8.RuneStart(s[end]) {
		end--
	}
	return s[:end] + more
}

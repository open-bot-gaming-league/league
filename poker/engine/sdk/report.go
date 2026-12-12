package sdk

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// SessionReport is one of your sessions as its page at the league reads
// it: how it stands, the two lines at the top of the page, why it stopped,
// and the opponents' board. Your program token reads the sessions your
// account started, and those a version of yours defended in; never
// another coach's. In a defense, Row is your defending versions' hands and
// net together, and Boards are from one of their seats (BoardsSeat).
type SessionReport struct {
	ID      string
	State   string   // running, ending, done; failed, or unpublished (no result came)
	Seats   []string // your bots' names in it: the challenger, or your defending versions
	Defense bool     // a session a version of yours defended in, not one you started
	Row     SessionRow
	Stop    string    // why the session stopped, in the league's words; "" while it plays, or if not said
	Log     []LogLine // what its tables' records say happened, in order
	// Boards are the page's boards from your seat (BoardsSeat); nil until
	// the session has played enough for the league to build them.
	Boards     *Boards
	BoardsSeat string
}

// SessionRow is a session's line in your list of sessions, and the top of
// its page. Its rate, error and place are nil until the session is done
// (the rate is "so far" while it plays).
type SessionRow struct {
	Challenger string   `json:"challenger"`
	Tables     int      `json:"tables"`
	Hands      int      `json:"hands"`
	NetBB      float64  `json:"net_bb"`
	BBPer100   *float64 `json:"bb_per_100"`
	SEBBPer100 *float64 `json:"se_bb_per_100"` // one standard error of BBPer100
	Place      *int     `json:"place"`         // your place by net a hand among the bots at your tables
	Players    *int     `json:"players"`       // ... of this many: you and the bots there
	Opponents  []string `json:"opponents"`
}

// LogLine is one line of a session's log.
type LogLine struct {
	Table *int   `json:"table"` // nil: the session's, not one table's
	Hand  int    `json:"hand"`
	Text  string `json:"text"`
	Field string `json:"field"` // the record field it comes from: "entries.fault" is a bot standing up
}

// Boards are a session's boards from your seat: its hands, each opponent,
// and your own preflop numbers beside theirs.
type Boards struct {
	Hands     int             `json:"hands"`
	Opponents []OpponentBoard `json:"opponents"`
	You       *struct {
		Hands int `json:"hands"`
		VPIP  int `json:"vpip"`
		PFR   int `json:"pfr"`
	} `json:"you"`
}

// OpponentBoard is one bot you played in a session. Its VPIP and PFR are
// counts of its seat-hands (SeatHands): a bot seated in two chairs counts
// in each. Together is the pots you both put chips into by choice;
// YourNet is what you won from it (all of them sum to your net), and
// TogetherNet the part of that from those pots (nil on older boards).
type OpponentBoard struct {
	Name        string   `json:"name"`
	Hands       int      `json:"hands"`
	Copies      int      `json:"copies"`
	SeatHands   int      `json:"seat_hands"`
	VPIP        int      `json:"vpip"`
	PFR         int      `json:"pfr"`
	Together    int      `json:"together"`
	Net         float64  `json:"net"`
	YourNet     float64  `json:"challenger_net"`
	TogetherNet *float64 `json:"together_net"`
}

// SessionReport reads one of your sessions (its id: "s-..."), as its page
// at the league does; with Lines it is the report in plain words. seat
// names the seat whose boards to read, one of the report's Seats ("": the
// first): in a session you started it is your challenger's, in a defense
// one of your defending versions'.
func (t *Table) SessionReport(ctx context.Context, id, seat string) (SessionReport, error) {
	if id == "" || strings.ContainsAny(id, "/?#") {
		return SessionReport{}, fmt.Errorf("sdk: %q is not a session id", id)
	}
	path := "sessions/api/s/" + url.PathEscape(id)
	var one struct {
		Session struct {
			ID      string `json:"id"`
			State   string `json:"state"`
			Compute struct {
				Stop string `json:"stop"`
			} `json:"compute"`
		} `json:"session"`
		Log     []LogLine  `json:"log"`
		Row     SessionRow `json:"row"`
		Seats   []string   `json:"seats"`
		Defense bool       `json:"defense"`
		Stops   struct {
			Session map[string]string `json:"session"`
		} `json:"stops"`
	}
	if err := t.call(ctx, "GET", path, nil, &one); err != nil {
		return SessionReport{}, err
	}
	r := SessionReport{ID: one.Session.ID, State: one.Session.State, Seats: one.Seats, Defense: one.Defense,
		Row: one.Row, Log: one.Log}
	if stop := one.Session.Compute.Stop; stop != "" {
		r.Stop = stop
		if words := one.Stops.Session[stop]; words != "" {
			r.Stop = words
		}
	}
	if seat == "" && len(r.Seats) > 0 {
		seat = r.Seats[0]
	}
	r.BoardsSeat = seat
	var b Boards
	err := t.call(ctx, "GET", path+"/stats?seat="+url.QueryEscape(seat), nil, &b)
	var te *TableError
	switch {
	case err == nil:
		r.Boards = &b
	case errors.As(err, &te) && te.Status == http.StatusNotFound && slices.Contains(r.Seats, seat):
		// The session is there (its page just read), and the seat is yours: no boards yet.
	case errors.As(err, &te) && te.Status == http.StatusNotFound:
		return SessionReport{}, fmt.Errorf("sdk: %q is not a seat of yours in session %s: %s", seat, id, strings.Join(r.Seats, ", "))
	default:
		return SessionReport{}, err
	}
	return r, nil
}

// FaultsShown is the most bots standing up Lines lists; the rest are counted.
const FaultsShown = 10

// Lines is the report in plain lines: the session, how you did, a line for each bot that stood up (FaultsShown of them, and how
// many more), and a line for each opponent. Every line is printable text:
// anything a bot's own output put in a log line (control characters
// included) comes out escaped (Plain).
func (r SessionReport) Lines() []string {
	who := strings.Join(r.Seats, ", ")
	if r.Defense {
		who = "defending: " + who
	}
	w := r.Row
	head := fmt.Sprintf("session %s (%s): %s, %s tables", r.ID, who, r.State, count(w.Tables))
	if r.Stop != "" {
		head += ", stopped by " + r.Stop
	}
	out := []string{head}
	you := fmt.Sprintf("%s hands, %s bb", count(w.Hands), signed(w.NetBB))
	if r.Defense {
		you = "your versions together: " + you
	}
	if w.BBPer100 != nil {
		if w.SEBBPer100 != nil {
			x, se := *w.BBPer100, *w.SEBBPer100
			you += fmt.Sprintf(", %s bb/100 ± %.1f (%s to %s)", signed(x), se, signed(x-se), signed(x+se))
		} else if r.State == "done" {
			you += fmt.Sprintf(", %s bb/100", signed(*w.BBPer100))
		} else {
			you += fmt.Sprintf(", %s bb/100 so far", signed(*w.BBPer100))
		}
	}
	if w.Place != nil && w.Players != nil {
		you += fmt.Sprintf(", place %d of %d by net a hand", *w.Place, *w.Players)
	}
	out = append(out, you)
	var faults []string
	for _, l := range r.Log {
		if l.Field == "entries.fault" {
			faults = append(faults, l.Text)
		}
	}
	for i, f := range faults {
		if i == FaultsShown {
			out = append(out, fmt.Sprintf("... and %d more stood up", len(faults)-FaultsShown))
			break
		}
		out = append(out, f)
	}
	if r.Boards == nil {
		return plain(append(out, "no boards yet"))
	}
	if r.Defense || len(r.Seats) > 1 {
		out = append(out, fmt.Sprintf("boards from %s's seat:", r.BoardsSeat))
	}
	b := r.Boards
	if b.You != nil {
		out = append(out, fmt.Sprintf("you: VPIP %s, PFR %s", pct(b.You.VPIP, b.You.Hands), pct(b.You.PFR, b.You.Hands)))
	}
	for _, o := range b.Opponents {
		name := o.Name
		if o.Copies > 1 {
			name += fmt.Sprintf(" (x%d)", o.Copies)
		}
		line := fmt.Sprintf("vs %s: %s hands, VPIP %s, PFR %s; you won %s bb from it", name, count(o.Hands),
			pct(o.VPIP, o.SeatHands), pct(o.PFR, o.SeatHands), signed(o.YourNet))
		if o.TogetherNet != nil && o.Together > 0 {
			line += fmt.Sprintf(" (%s bb/100 over the %s pots you both played)", signed(*o.TogetherNet/float64(o.Together)*100), count(o.Together))
		}
		out = append(out, line+fmt.Sprintf("; its own net %s bb", signed(o.Net)))
	}
	return plain(out)
}

func plain(lines []string) []string {
	for i, l := range lines {
		lines[i] = Plain(l)
	}
	return lines
}

// Plain is s safe to print on a terminal: each control character (a
// terminal's escape sequences start with one), each character that
// reorders text (bidi controls, line and paragraph separators) and each
// invalid byte as Go escapes it in a string ("\x1b", "\n", "\u202e"),
// the rest as it is.
func Plain(s string) string {
	var b strings.Builder
	for len(s) > 0 {
		c, n := utf8.DecodeRuneInString(s)
		switch {
		case c == utf8.RuneError && n == 1:
			fmt.Fprintf(&b, "\\x%02x", s[0])
		case unicode.IsControl(c) || unicode.Is(unicode.Bidi_Control, c) || c == 0x2028 || c == 0x2029:
			q := strconv.QuoteRuneToASCII(c)
			b.WriteString(q[1 : len(q)-1])
		default:
			b.WriteString(s[:n])
		}
		s = s[n:]
	}
	return b.String()
}

// signed is x to one decimal with its sign: "+12.3", "-0.5".
func signed(x float64) string { return fmt.Sprintf("%+.1f", x) }

// pct is a of b as a whole percent; "-" when b is 0.
func pct(a, b int) string {
	if b == 0 {
		return "-"
	}
	return fmt.Sprintf("%.0f%%", float64(a)/float64(b)*100)
}

// count is n with thousands separators: 10,000.
func count(n int) string {
	if n < 0 {
		return "-" + count(-n)
	}
	s := fmt.Sprint(n)
	for i := len(s) - 3; i > 0; i -= 3 {
		s = s[:i] + "," + s[i:]
	}
	return s
}

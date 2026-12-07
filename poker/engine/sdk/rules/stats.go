package rules

import (
	"fmt"
	"slices"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Stats counts what each chair at the table does, for rules such as
// "villain.vpip: > 40% min 30". A count is a number of chances (Of) and
// how many of them went the stat's way (Yes).
//
// A bot sees a hand only when it is asked to act, so a chance counts
// only when the bot saw the chair's move. One move is inferred: when the
// bot's own bet or raise (before the river, not all-in) ended the hand,
// every seat that could have called it without going all-in folded.
// Seats are chairs: a new player in a chair inherits its counts.
type Stats struct {
	chairs map[int]*chair

	hand    int       // the hand being watched
	last    sdk.State // its latest state
	acted   sdk.Action
	watched bool
}

type chair struct {
	hands int
	stat  map[string]*Count
}

// Count is one stat's chances and hits.
type Count struct{ Yes, Of int }

// Share is Yes/Of; 0 with no chances.
func (c Count) Share() float64 {
	if c.Of == 0 {
		return 0
	}
	return float64(c.Yes) / float64(c.Of)
}

// statNames are the stats a rule can read, with what they count.
var statNames = map[string]string{
	"vpip":              "put chips in before the flop by choice (a call or raise), of hands seen",
	"pfr":               "raised before the flop, of hands seen",
	"limp":              "called the big blind as the first in, of chances to open",
	"3bet":              "re-raised an open, of chances",
	"4bet":              "re-raised a 3-bet, of chances",
	"fold_to_3bet":      "folded an open to a 3-bet, of chances",
	"cbet":              "bet the flop as the preflop raiser when first to bet, of chances",
	"fold_to_cbet":      "folded to a flop bet from the preflop raiser, of chances",
	"check_raise":       "raised a flop bet after checking, of chances",
	"fold_to_4bet":      "folded a 3-bet to a 4-bet, of chances",
	"barrel":            "bet the turn after making the flop's last bet or raise, when first to bet, of chances",
	"fold_to_barrel":    "folded to a turn bet from the flop's last bettor, of chances",
	"fold_to_river_bet": "folded to the river's first bet, of chances",
	"aggression":        "bets and raises among bets, raises and calls after the flop",
}

// NewStats is empty counts.
func NewStats() *Stats { return &Stats{chairs: map[int]*chair{}} }

// See records a state the bot is shown; call it before the bot acts.
func (st *Stats) See(s sdk.State) {
	if st.watched && s.Hand != st.hand {
		st.finish()
	}
	st.hand, st.last, st.watched = s.Hand, s, true
}

// Acted records the move the bot made in the state it was last shown.
func (st *Stats) Acted(a sdk.Action) { st.acted = a }

// Get is chair's count for stat, and the hands the chair was seen in.
func (st *Stats) Get(seat int, stat string) (Count, int) {
	c := st.chairs[seat]
	if c == nil {
		return Count{}, 0
	}
	if x := c.stat[stat]; x != nil {
		return *x, c.hands
	}
	return Count{}, c.hands
}

func (st *Stats) chair(seat int) *chair {
	c := st.chairs[seat]
	if c == nil {
		c = &chair{stat: map[string]*Count{}}
		st.chairs[seat] = c
	}
	return c
}

func (st *Stats) count(seat int, stat string, yes bool) {
	c := st.chair(seat)
	x := c.stat[stat]
	if x == nil {
		x = &Count{}
		c.stat[stat] = x
	}
	x.Of++
	if yes {
		x.Yes++
	}
}

// finish counts the hand being watched.
func (st *Stats) finish() {
	s := st.last
	events := slices.Clone(s.History)
	a := st.acted
	if a.Kind == sdk.Raise && s.Round < sdk.River && a.To < s.InRound+s.Stack {
		// The bot's bet ended the hand: whoever could call it folded.
		events = append(events, sdk.Event{Seat: s.Seat, Round: s.Round, Kind: sdk.Raise, To: a.To})
		for i, x := range s.Seats {
			if i != s.Seat && !x.Folded && x.Stack > 0 && x.Stack+x.InRound > a.To {
				events = append(events, sdk.Event{Seat: i, Round: s.Round, Kind: sdk.Fold})
			}
		}
	}
	for i := range s.Seats {
		if i != s.Seat {
			st.chair(i).hands++
		}
	}
	st.countHand(events, s.Seat)
}

// countHand counts every chance in a hand's moves (the hero's own are
// skipped).
func (st *Stats) countHand(events []sdk.Event, hero int) {
	raises, opener, preRaiser, threeBettor := 0, -1, -1, -1
	vpip, pfr := map[int]bool{}, map[int]bool{} // by chair, for chairs seen moving before the flop
	flopRaises, flopFirst := 0, -1
	flopChecked := map[int]bool{}
	flopLast, turnRaises, turnFirst, riverRaises := -1, 0, -1, 0
	for _, e := range events {
		mine := e.Seat == hero
		raise := e.Kind == sdk.Raise
		switch e.Round {
		case sdk.Preflop:
			if !mine {
				if _, ok := vpip[e.Seat]; !ok && raises == 0 {
					st.count(e.Seat, "limp", e.Kind == sdk.Call)
				}
				vpip[e.Seat] = vpip[e.Seat] || raise || e.Kind == sdk.Call
				pfr[e.Seat] = pfr[e.Seat] || raise
				switch {
				case raises == 3 && e.Seat == threeBettor:
					st.count(e.Seat, "fold_to_4bet", e.Kind == sdk.Fold)
				case raises == 1 && e.Seat != preRaiser:
					st.count(e.Seat, "3bet", raise)
				case raises == 2 && e.Seat == opener:
					st.count(e.Seat, "fold_to_3bet", e.Kind == sdk.Fold)
					st.count(e.Seat, "4bet", raise)
				case raises == 2 && e.Seat != preRaiser:
					st.count(e.Seat, "4bet", raise)
				}
			}
			if raise {
				if raises == 0 {
					opener = e.Seat
				}
				if raises == 1 {
					threeBettor = e.Seat
				}
				raises++
				preRaiser = e.Seat
			}
		case sdk.Flop:
			if !mine {
				switch {
				case flopRaises == 0 && e.Seat == preRaiser:
					st.count(e.Seat, "cbet", raise)
				case flopRaises == 1 && flopFirst == preRaiser && flopChecked[e.Seat]:
					st.count(e.Seat, "check_raise", raise)
					st.count(e.Seat, "fold_to_cbet", e.Kind == sdk.Fold)
				case flopRaises == 1 && flopFirst == preRaiser:
					st.count(e.Seat, "fold_to_cbet", e.Kind == sdk.Fold)
				case flopRaises == 1 && flopChecked[e.Seat]:
					st.count(e.Seat, "check_raise", raise)
				}
			}
			if e.Kind == sdk.Check {
				flopChecked[e.Seat] = true
			}
			if raise {
				if flopRaises == 0 {
					flopFirst = e.Seat
				}
				flopRaises++
				flopLast = e.Seat
			}
		case sdk.Turn:
			if !mine {
				switch {
				case turnRaises == 0 && e.Seat == flopLast:
					st.count(e.Seat, "barrel", raise)
				case turnRaises == 1 && turnFirst == flopLast && e.Seat != flopLast:
					st.count(e.Seat, "fold_to_barrel", e.Kind == sdk.Fold)
				}
			}
			if raise {
				if turnRaises == 0 {
					turnFirst = e.Seat
				}
				turnRaises++
			}
		case sdk.River:
			if !mine && riverRaises == 1 {
				st.count(e.Seat, "fold_to_river_bet", e.Kind == sdk.Fold)
			}
			if raise {
				riverRaises++
			}
		}
		if e.Round > sdk.Preflop && !mine && (raise || e.Kind == sdk.Call) {
			st.count(e.Seat, "aggression", raise)
		}
	}
	for seat, yes := range vpip {
		st.count(seat, "vpip", yes)
		st.count(seat, "pfr", pfr[seat])
	}
}

// describe is a count in words for the trace: "vpip 12/30 (40%)".
func describe(stat string, c Count) string {
	return fmt.Sprintf("%s %d/%d", stat, c.Yes, c.Of)
}

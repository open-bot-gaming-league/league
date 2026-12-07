package rules

import (
	"math"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Spot is everything a rule's conditions read about one decision: the
// state the seat sees, put into the words rules use. NewSpot builds it;
// the numbers that cost time (Equity) are worked out on first use.
type Spot struct {
	State sdk.State
	Book  *Book // for the equity sample count
	Stats *Stats

	Street   string // preflop, flop, turn, river
	Position string // UTG, HJ, CO, BTN, SB, BB (see positionNames)
	Players  int    // seats not folded, the hero's included
	Villain  int    // the chair of the hand's last raiser other than the hero still in it; -1 if none

	// Action words: preflop the betting faced (unopened, limped, open,
	// 3bet, 4bet, 5bet); after the flop unopened, bet, raise, reraise,
	// with the line words cbet, donk, check_raise and checked_to.
	Action  map[string]bool
	Limpers int    // preflop calls of the big blind before any raise
	Callers int    // calls of the current bet by others since it was made
	Opener  string // the position of the first preflop raiser, "" if none
	HeroWas string // the hero's last preflop move: limper, opener, caller, 3bettor, 4bettor; "" if none
	// Aggressor is the last raiser of the previous street, as hero,
	// villain or none; Prev says how the previous street went:
	// checked_through, and the hero's moves on it as hero_checked,
	// hero_called, hero_bet (a bet or raise).
	Aggressor string
	Prev      map[string]bool
	// PotType is how the pot was raised before the flop: limped (no
	// raise), single_raised, 3bet, 4bet (or more); before the flop, so far.
	PotType string
	// Line is the hero's moves on each finished street after the flop,
	// as hero_checked_flop, hero_called_turn, hero_bet_flop (a bet or
	// raise), and checked_through_flop / _turn for a street with no bet.
	Line map[string]bool
	// StreetBet is each finished street's first bet as a share of the pot
	// when the street began (NaN with no bet, or a street not finished).
	StreetBet [4]float64

	InPosition bool // after the flop the hero acts after the villain (or, with no villain, after every live seat)

	Starting Starting // the hole cards as a starting hand
	Hand     Hand     // after the flop
	Board    Board    // after the flop

	// Numbers, in big blinds where they are chips.
	Pot, Call, Effective float64
	Price, MDF, SPR      float64 // price = call / (pot + call); mdf = (pot - call) / pot; spr = effective / pot
	Implied              float64 // effective / call; NaN with nothing to call
	Bet                  float64 // the bet faced as a share of the pot before it: call / (pot - call); NaN with nothing to call
	SizeBB               float64 // the chips a call matches (the most any seat has put in this round), in big blinds

	equity float64 // NaN until asked
}

// The streets, by sdk.Round.
var streetNames = [...]string{"preflop", "flop", "turn", "river"}

// positionOf names chair seat at a table of n chairs with the button at
// button. Counting from the button: BTN, SB, BB; then the first chair to
// speak before the flop is UTG at five or more chairs, and the chairs
// before the button are, from the back, CO, HJ, LJ, MP. Heads-up the
// button is SB (it posts the small blind) and the other chair BB.
func positionOf(seat, button, n int) string {
	d := (seat - button + n) % n
	if n == 2 {
		return [...]string{"SB", "BB"}[d]
	}
	switch {
	case d == 0:
		return "BTN"
	case d == 1:
		return "SB"
	case d == 2:
		return "BB"
	case d == 3 && n >= 5:
		return "UTG"
	}
	back := [...]string{"CO", "HJ", "LJ", "MP", "UTG1"}
	if k := n - 1 - d; k < len(back) {
		return back[k]
	}
	return "UTG1"
}

// postflopOrder is how many seats speak before the chair after the flop:
// the small blind first, the button last (heads-up, the big blind first).
func postflopOrder(seat, button, n int) int {
	if n == 2 {
		return 1 - (seat-button+n)%n
	}
	return (seat - button - 1 + n) % n
}

// preflopOrder is how many seats speak before the chair before the flop:
// the first after the big blind first, the big blind last (heads-up, the
// button first).
func preflopOrder(seat, button, n int) int {
	if n == 2 {
		return (seat - button + n) % n
	}
	return (seat - button - 3 + 2*n) % n
}

// NewSpot reads a decision.
func NewSpot(s sdk.State, b *Book, st *Stats) *Spot {
	n := len(s.Seats)
	bb := float64(s.BigBlind)
	sp := &Spot{State: s, Book: b, Stats: st, Street: streetNames[s.Round], Villain: -1, Action: map[string]bool{}, Prev: map[string]bool{}, Line: map[string]bool{}, equity: math.NaN()}
	for i := range sp.StreetBet {
		sp.StreetBet[i] = math.NaN()
	}
	sp.Position = positionOf(s.Seat, s.Button, n)
	for _, x := range s.Seats {
		if !x.Folded {
			sp.Players++
		}
	}
	sp.Starting = StartingOf(s.Hole)
	if s.Round > sdk.Preflop {
		sp.Hand = Classify(s.Hole, s.Board)
		sp.Board = BoardOf(s.Board)
	}
	sp.readHistory()

	// Numbers.
	most := 0
	for i, x := range s.Seats {
		if i != s.Seat && !x.Folded && x.Stack+x.InRound > most {
			most = x.Stack + x.InRound
		}
	}
	eff := min(s.Stack+s.InRound, most) - s.InRound // chips behind that can still be matched
	eff = max(eff, 0)
	sp.Pot, sp.Call, sp.Effective = float64(s.Pot)/bb, float64(s.Legal.Call)/bb, float64(eff)/bb
	sp.Price = sp.Call / (sp.Pot + sp.Call)
	sp.MDF = (sp.Pot - sp.Call) / sp.Pot
	sp.SPR = sp.Effective / sp.Pot
	sp.Implied, sp.Bet = math.NaN(), math.NaN()
	if s.Legal.Call > 0 {
		sp.Implied = sp.Effective / sp.Call
		sp.Bet = sp.Call / (sp.Pot - sp.Call)
	}
	for _, x := range s.Seats {
		sp.SizeBB = max(sp.SizeBB, float64(x.InRound)/bb)
	}
	return sp
}

// Equity is the hero's share of pots against one random hand, the rest
// of the board dealt at random: before the flop
// from the starting-hand table, after it sampled from State.Rand.
func (sp *Spot) Equity() float64 {
	if math.IsNaN(sp.equity) {
		if sp.State.Round == sdk.Preflop {
			sp.equity = sp.Starting.Equity()
		} else {
			sp.equity = sp.State.Equity(sp.Book.equitySamples())
		}
	}
	return sp.equity
}

// street sums up one street's moves.
type street struct {
	raises      int
	firstBettor int // -1 if none
	lastRaiser  int // -1 if none
	callers     int // calls by others than the hero since the last raise
	limpers     int // calls before any raise
	checked     map[int]bool
	checkRaise  bool // the last raise came from a seat that had checked on this street
}

func sumUp(events []sdk.Event, hero int) street {
	st := street{firstBettor: -1, lastRaiser: -1, checked: map[int]bool{}}
	for _, e := range events {
		switch e.Kind {
		case sdk.Raise:
			if st.raises == 0 {
				st.firstBettor = e.Seat
			}
			st.raises++
			st.lastRaiser = e.Seat
			st.callers = 0
			st.checkRaise = st.checked[e.Seat]
		case sdk.Call:
			if st.raises == 0 {
				st.limpers++
			} else if e.Seat != hero {
				st.callers++
			}
		case sdk.Check:
			st.checked[e.Seat] = true
		}
	}
	return st
}

// readHistory turns the hand's moves into the action words.
func (sp *Spot) readHistory() {
	s := sp.State
	var streets [4][]sdk.Event
	for _, e := range s.History {
		streets[e.Round] = append(streets[e.Round], e)
	}
	now := sumUp(streets[s.Round], s.Seat)
	for i := len(s.History) - 1; i >= 0; i-- {
		if e := s.History[i]; e.Kind == sdk.Raise && e.Seat != s.Seat && !s.Seats[e.Seat].Folded {
			sp.Villain = e.Seat
			break
		}
	}
	// Preflop roles: the opener, the limpers, the hero's last move.
	raises := 0
	for _, e := range streets[sdk.Preflop] {
		if e.Kind == sdk.Raise && raises == 0 {
			sp.Opener = positionOf(e.Seat, s.Button, len(s.Seats))
		}
		if e.Seat == s.Seat {
			switch {
			case e.Kind == sdk.Call && raises == 0:
				sp.HeroWas = "limper"
			case e.Kind == sdk.Call:
				sp.HeroWas = "caller"
			case e.Kind == sdk.Raise:
				sp.HeroWas = [...]string{"opener", "3bettor", "4bettor"}[min(raises, 2)]
			}
		}
		if e.Kind == sdk.Raise {
			raises++
		}
	}
	sp.PotType = [...]string{"limped", "single_raised", "3bet", "4bet"}[min(raises, 3)]
	// The finished streets after the flop: the hero's line and the first
	// bet's size, against the pot when the street began (the pot now less
	// every chip added on that street and since).
	added := 0
	for r := s.Round; r >= sdk.Flop; r-- {
		for _, e := range streets[r] {
			added += e.Cost
		}
		if r == s.Round {
			continue
		}
		name := streetNames[r]
		bet := -1
		for _, e := range streets[r] {
			if e.Seat == s.Seat && e.Kind != sdk.Fold {
				sp.Line["hero_"+[...]string{"folded", "checked", "called", "bet"}[e.Kind]+"_"+name] = true
			}
			if e.Kind == sdk.Raise && bet < 0 {
				bet = e.To
			}
		}
		if bet < 0 {
			sp.Line["checked_through_"+name] = true
		} else if start := s.Pot - added; start > 0 {
			sp.StreetBet[r] = float64(bet) / float64(start)
		}
	}
	sp.Limpers = sumUp(streets[sdk.Preflop], s.Seat).limpers
	sp.Callers = now.callers
	if s.Round == sdk.Preflop {
		sp.Action[[...]string{"unopened", "open", "3bet", "4bet", "5bet"}[min(now.raises, 4)]] = true
		if now.raises == 0 && now.limpers > 0 {
			sp.Action = map[string]bool{"limped": true}
		}
	} else {
		sp.Action[[...]string{"unopened", "bet", "raise", "reraise"}[min(now.raises, 3)]] = true
		if now.raises == 0 && len(now.checked) > 0 {
			sp.Action["checked_to"] = true
		}
		prev := sumUp(streets[s.Round-1], s.Seat)
		switch prev.lastRaiser {
		case -1:
			sp.Aggressor = "none"
		case s.Seat:
			sp.Aggressor = "hero"
		default:
			sp.Aggressor = "villain"
		}
		if now.raises >= 1 && now.firstBettor != s.Seat && prev.lastRaiser != -1 {
			if now.firstBettor == prev.lastRaiser {
				sp.Action["cbet"] = true
			} else {
				sp.Action["donk"] = true
			}
		}
		if now.raises >= 2 && now.checkRaise && now.lastRaiser != s.Seat {
			sp.Action["check_raise"] = true
		}
		sp.Prev["checked_through"] = prev.raises == 0
		for _, e := range streets[s.Round-1] {
			if e.Seat == s.Seat {
				sp.Prev["hero_"+[...]string{"folded", "checked", "called", "bet"}[e.Kind]] = true
			}
		}
	}
	// Position against the villain, or against every live seat.
	n := len(s.Seats)
	me := postflopOrder(s.Seat, s.Button, n)
	sp.InPosition = true
	for i, x := range s.Seats {
		if i == s.Seat || x.Folded || sp.Villain >= 0 && i != sp.Villain {
			continue
		}
		if postflopOrder(i, s.Button, n) > me {
			sp.InPosition = false
		}
	}
}

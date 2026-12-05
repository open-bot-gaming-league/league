package rules

import "github.com/open-bot-gaming-league/league/poker/engine/sdk"

// view is what the engine reads from a State.
type view struct {
	pot, stack int
	toCall     int // what a call costs, capped by the stack
	bet        int // its chips in this round
	bb         int
	hole       [2]sdk.Card
	board      []sdk.Card
	round      sdk.Round
	dealt      int  // seats dealt into this hand
	live       int  // dealt seats not folded
	toButton   int  // dealt seats from the button back to this one: 0 on the button
	raises     int  // bets and raises this round (blinds are not moves)
	aggressor  bool // it made the last raise of the previous round (before the flop: of this round so far)
	effStack   int  // its stack and round chips, against the largest live opponent's
	facingAll  bool // the last raise this round was all-in by another seat, and it has a call to make
}

// lastRaiser is the seat that made the last bet or raise in round r, or -1.
func lastRaiser(s sdk.State, r sdk.Round) int {
	who := -1
	for _, e := range s.History {
		if e.Round == r && e.Kind == sdk.Raise {
			who = e.Seat
		}
	}
	return who
}

func viewOf(s sdk.State) view {
	v := view{pot: s.Pot, stack: s.Stack, toCall: s.Legal.Call, bet: s.InRound, bb: s.BigBlind,
		hole: s.Hole, board: s.Board, round: s.Round}
	acted := make([]bool, len(s.Seats))
	for _, e := range s.History {
		if e.Seat >= 0 && e.Seat < len(acted) {
			acted[e.Seat] = true
		}
		if e.Round == s.Round && e.Kind == sdk.Raise {
			v.raises++
		}
	}
	// A seat sitting a hand out shows folded with no move; every seat dealt
	// in either has not folded or folded by a move.
	dealt := make([]bool, len(s.Seats))
	opp := 0
	for j, o := range s.Seats {
		dealt[j] = !o.Folded || acted[j]
		if dealt[j] {
			v.dealt++
		}
		if dealt[j] && !o.Folded {
			v.live++
			if j != s.Seat {
				opp = max(opp, o.Stack+o.InRound)
			}
		}
	}
	v.effStack = min(s.Stack+s.InRound, opp)
	n := len(s.Seats)
	for k := 0; k < n; k++ {
		j := ((s.Button-k)%n + n) % n
		if j == s.Seat {
			break
		}
		if dealt[j] {
			v.toButton++
		}
	}
	if s.Round == sdk.Preflop {
		v.aggressor = lastRaiser(s, sdk.Preflop) == s.Seat
	} else {
		v.aggressor = lastRaiser(s, s.Round-1) == s.Seat
	}
	if a := lastRaiser(s, s.Round); v.toCall > 0 && a >= 0 && a != s.Seat && s.Seats[a].Stack == 0 {
		v.facingAll = true
	}
	return v
}

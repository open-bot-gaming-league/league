package search

import "github.com/open-bot-gaming-league/league/poker/engine/sdk"

// model is what the bot has seen each chair do this session: how often it
// folds, calls and raises when facing a bet, and checks or bets when not.
// The search's opponents play from these frequencies. A chair's counts
// start from a prior worth a few hands, so a chair the bot has barely seen
// plays like a typical loose table.
type model struct {
	chairs [MaxSeats]habits
	hand   int // the hand whose history has been read up to seen
	seen   int
}

type habits struct {
	fold, call, raise float64 // facing a bet
	check, bet        float64 // not facing one
}

var prior = habits{fold: 4, call: 4.5, raise: 1.5, check: 7, bet: 3}

func newModel() *model {
	m := &model{}
	for i := range m.chairs {
		m.chairs[i] = prior
	}
	return m
}

// read counts the moves in s.History it has not counted yet: the bot sees
// a hand's history each time it acts, so it reads from where it stopped.
func (m *model) read(s sdk.State) {
	if s.Hand != m.hand {
		m.hand, m.seen = s.Hand, 0
	}
	maxIn, round := s.BigBlind, sdk.Preflop
	for i, e := range s.History {
		if e.Round != round {
			maxIn, round = 0, e.Round
		}
		before := e.To - e.Cost
		facing := before < maxIn
		if i >= m.seen && e.Seat != s.Seat && e.Seat < MaxSeats {
			h := &m.chairs[e.Seat]
			switch {
			case facing && e.Kind == sdk.Fold:
				h.fold++
			case facing && e.Kind == sdk.Call:
				h.call++
			case facing && e.Kind == sdk.Raise:
				h.raise++
			case !facing && e.Kind == sdk.Raise:
				h.bet++
			case !facing:
				h.check++ // a check, or a fold with nothing to call
			}
		}
		maxIn = max(maxIn, e.To)
	}
	m.seen = len(s.History)
}

// Moves of the search's opponents, and the share of each.
const (
	oppFold = iota
	oppCall // or check
	oppRaise
	oppMoves
)

// odds is seat i's chances of folding, calling and raising in g now, the
// moves it cannot make left out.
func (m *model) odds(g *game, i int, raise bool) (p [oppMoves]float64) {
	h := &m.chairs[i]
	if g.facing(i) {
		p = [oppMoves]float64{h.fold, h.call, h.raise}
	} else {
		p = [oppMoves]float64{0, h.check, h.bet}
	}
	if !raise || !g.canRaise(i) {
		p[oppRaise] = 0
	}
	t := p[0] + p[1] + p[2]
	for k := range p {
		p[k] /= t
	}
	return p
}

// past lists each opponent's moves so far this hand, as the card-aware
// deal weighs them: the chances the model gives each now, card-blind, and
// the move taken.
func (m *model) past(s sdk.State, out *[MaxSeats][]pastMove) {
	for i := range out {
		out[i] = out[i][:0]
	}
	maxIn, round := s.BigBlind, sdk.Preflop
	for _, e := range s.History {
		if e.Round != round {
			maxIn, round = 0, e.Round
		}
		facing := e.To-e.Cost < maxIn
		maxIn = max(maxIn, e.To)
		if e.Seat == s.Seat || e.Seat >= MaxSeats {
			continue
		}
		h := &m.chairs[e.Seat]
		pm := pastMove{board: boardSize(int(e.Round)), took: oppCall}
		if facing {
			pm.p = [oppMoves]float64{h.fold, h.call, h.raise}
		} else {
			pm.p = [oppMoves]float64{0, h.check, h.bet}
		}
		t := pm.p[0] + pm.p[1] + pm.p[2]
		for k := range pm.p {
			pm.p[k] /= t
		}
		switch e.Kind {
		case sdk.Fold:
			continue // a folded seat is dealt nothing
		case sdk.Raise:
			pm.took = oppRaise
		}
		out[e.Seat] = append(out[e.Seat], pm)
	}
}

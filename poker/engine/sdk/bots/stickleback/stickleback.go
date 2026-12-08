// Package stickleback is a small parameterized six-seat poker policy.
package stickleback

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"math"
)

// Genome holds the numeric settings for the policy.
type Genome struct {
	OpenUTG            float64
	OpenHJ             float64
	OpenCO             float64
	OpenBTN            float64
	OpenSB             float64
	OpenBB             float64
	OpenSize           float64
	IsoRange           float64
	IsoSize            float64
	IsoPerLimper       float64
	ThreeIP            float64
	ThreeOOP           float64
	ThreeSizeIP        float64
	ThreeSizeOOP       float64
	CallIP             float64
	CallOOP            float64
	CallBB             float64
	Jam                float64
	CallThree          float64
	CbetFreq           float64
	CbetSize           float64
	VPIPCenter         float64
	VPIPThree          float64
	VPIPCall           float64
	VPIPValue          float64
	MultiwayValue      float64
	FlopValue          float64
	FlopValueSize      float64
	FlopBluff          float64
	FlopBluffSize      float64
	FlopCallPad        float64
	FlopCallEquityMax  float64
	TurnValue          float64
	TurnValueSize      float64
	TurnBluff          float64
	TurnBluffSize      float64
	TurnCallPad        float64
	TurnCallEquityMax  float64
	RiverValue         float64
	RiverValueSize     float64
	RiverBluff         float64
	RiverBluffSize     float64
	RiverCallPad       float64
	RiverCallEquityMax float64
	CallOffsetUTG      float64
	CallOffsetCO       float64
	CallOffsetBTN      float64
	CallOffsetSB       float64
	CallOffsetBB       float64
	AggThree           float64
	AggCall            float64
	AggValue           float64
	AggBluff           float64
	PairValue          float64
	PairBluff          float64
	FlushValue         float64
	FlushBluff         float64
}

// Bot learns only a smoothed per-seat VPIP from previous hands at this table.
type Bot struct {
	G                         Genome
	hand                      int
	last                      []sdk.Event
	seen, invested            [9]int
	postDecisions, postRaises [9]int
}

func New(g Genome) *Bot { return &Bot{G: g} }

func (b *Bot) observe(s sdk.State) {
	if s.Hand != b.hand {
		if b.hand != 0 {
			var paid [9]bool
			for _, e := range b.last {
				if e.Round != sdk.Preflop {
					b.postDecisions[e.Seat]++
					if e.Kind == sdk.Raise {
						b.postRaises[e.Seat]++
					}
				}
				if e.Round == sdk.Preflop && e.Cost > 0 && (e.Kind == sdk.Call || e.Kind == sdk.Raise) {
					paid[e.Seat] = true
				}
			}
			for i := range s.Seats {
				b.seen[i]++
				if paid[i] {
					b.invested[i]++
				}
			}
		}
		b.hand = s.Hand
	}
	b.last = append(b.last[:0], s.History...)
}

func (b *Bot) shift(i int) float64 {
	if i < 0 {
		return 0
	}
	return (float64(b.invested[i])+20*b.G.VPIPCenter)/float64(b.seen[i]+20) - b.G.VPIPCenter
}

func (b *Bot) Act(s sdk.State) sdk.Action {
	g := b.G
	b.observe(s)
	d := (s.Seat - s.Button + len(s.Seats)) % len(s.Seats)
	if s.Round == sdk.Preflop {
		top := rankOf(s.Hole)
		n := s.FullRaises()
		limps := s.Limpers()
		ip := s.InPosition()
		v := b.shift(s.LastRaiser(sdk.Preflop))
		faced := 0
		for _, q := range s.Seats {
			faced = max(faced, q.InRound)
		}
		switch n {
		case 0:
			cut := g.OpenUTG
			switch d {
			case 0:
				cut = g.OpenBTN
			case 1:
				cut = g.OpenSB
			case 2:
				cut = g.OpenBB
			case 4:
				cut = g.OpenHJ
			case 5:
				cut = g.OpenCO
			}
			if limps == 0 && top <= cut {
				return s.RaiseTo(int(math.Round(g.OpenSize * float64(s.BigBlind))))
			}
			if limps > 0 && top <= g.IsoRange {
				return s.RaiseTo(int(math.Round((g.IsoSize + g.IsoPerLimper*float64(limps)) * float64(s.BigBlind))))
			}
		case 1:
			r, z, c := g.ThreeOOP, g.ThreeSizeOOP, g.CallOOP
			if ip {
				r, z, c = g.ThreeIP, g.ThreeSizeIP, g.CallIP
			}
			c += g.callOffset(d)
			if s.IsBigBlind() {
				c = max(c, g.CallBB)
			}
			a := b.aggression(s.LastRaiser(sdk.Preflop))
			if top <= r+v*g.VPIPThree+a*g.AggThree {
				return s.RaiseTo(int(math.Round(z * float64(faced))))
			}
			if top <= max(0, min(1, c+v*g.VPIPCall+a*g.AggCall)) {
				return s.CheckOrCall()
			}
		default:
			if top <= g.Jam {
				return s.AllIn()
			}
			if top <= g.CallThree {
				return s.CheckOrCall()
			}
		}
		return s.CheckOrFold()
	}
	value, size, bluff, bluffSize, pad, ceiling := g.FlopValue, g.FlopValueSize, g.FlopBluff, g.FlopBluffSize, g.FlopCallPad, g.FlopCallEquityMax
	switch s.Round {
	case sdk.Turn:
		value, size, bluff, bluffSize, pad, ceiling = g.TurnValue, g.TurnValueSize, g.TurnBluff, g.TurnBluffSize, g.TurnCallPad, g.TurnCallEquityMax
	case sdk.River:
		value, size, bluff, bluffSize, pad, ceiling = g.RiverValue, g.RiverValueSize, g.RiverBluff, g.RiverBluffSize, g.RiverCallPad, g.RiverCallEquityMax
	}
	live := 0
	bet := false
	villain := -1
	for _, q := range s.Seats {
		if !q.Folded {
			live++
		}
	}
	for _, e := range s.History {
		if e.Round == s.Round && e.Kind == sdk.Raise {
			bet = true
			if e.Seat != s.Seat {
				villain = e.Seat
			}
		}
	}
	a := b.aggression(villain)
	if villain < 0 {
		// No current wager: use the mean over live opponents, not our own seat.
		for i, q := range s.Seats {
			if i != s.Seat && !q.Folded {
				a += b.aggression(i)
			}
		}
		a /= float64(max(1, live-1))
	}
	value += a * g.AggValue
	bluff += a * g.AggBluff
	paired, flush := textures(s.Board)
	if paired {
		value += g.PairValue
		bluff += g.PairBluff
	}
	if flush {
		value += g.FlushValue
		bluff += g.FlushBluff
	}
	eq := s.Equity(300)
	if eq > value+g.MultiwayValue*float64(max(0, live-2))-g.VPIPValue*b.shift(villain) {
		return s.RaisePot(size)
	}
	if !bet {
		if s.Round == sdk.Flop && s.LastRaiser(sdk.Preflop) == s.Seat && draw(s, g.CbetFreq) {
			return s.RaisePot(g.CbetSize)
		}
		if eq < .48 && draw(s, bluff) {
			return s.RaisePot(bluffSize)
		}
	}
	if s.Legal.Call == 0 || eq >= min(ceiling, s.Price()+pad) {
		return s.CheckOrCall()
	}
	return s.CheckOrFold()
}

func draw(s sdk.State, p float64) bool { return p >= 1 || p > 0 && s.Rand.Float64() < p }

func rankOf(h [2]sdk.Card) float64 {
	i, j := h[0].Rank(), h[1].Rank()
	if (h[0].Suit() == h[1].Suit()) != (i < j) {
		i, j = j, i
	}
	return ranking[i][j]
}

// callOffset gives the named six-max position shift; HJ is the reference.
func (g Genome) callOffset(d int) float64 {
	switch d {
	case 0:
		return g.CallOffsetBTN
	case 1:
		return g.CallOffsetSB
	case 2:
		return g.CallOffsetBB
	case 3:
		return g.CallOffsetUTG
	case 5:
		return g.CallOffsetCO
	}
	return 0
}

// aggression is a lagged postflop wager share of decisions visible before
// our last action of each observed hand, centered at a 20% prior.
func (b *Bot) aggression(i int) float64 {
	if i < 0 {
		return 0
	}
	return (float64(b.postRaises[i])+4)/float64(b.postDecisions[i]+20) - .2
}

func textures(board []sdk.Card) (paired, flush bool) {
	var ranks [13]int
	var suits [4]int
	for _, c := range board {
		r, k := c.Rank(), c.Suit()
		ranks[r]++
		suits[k]++
		paired = paired || ranks[r] >= 2
		flush = flush || suits[k] >= 3
	}
	return
}

package rules

import (
	"math"
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Bot plays one Config. It keeps no state between moves; its random
// draws come from the seat's State.Rand.
type Bot struct{ cfg Config }

// New is the bot that plays c, which must pass Check.
func New(c Config) (*Bot, error) {
	if err := c.Check(); err != nil {
		return nil, err
	}
	return &Bot{cfg: c}, nil
}

// Act is the sdk.Bot move: Decide with the seat's random source.
func (b *Bot) Act(s sdk.State) sdk.Action { return b.Decide(s, s.Rand) }

// Decide is the move for s, drawing from rng.
func (b *Bot) Decide(s sdk.State, rng *rand.Rand) sdk.Action {
	v, l := viewOf(s), s.Legal
	switch {
	case b.cfg.AllIn != nil && v.facingAll:
		return b.callAllIn(v, l, rng)
	case v.round == sdk.Preflop:
		return b.preflop(v, l, rng)
	}
	return b.postflop(v, l, rng)
}

func passive(l sdk.Legal) sdk.Action {
	if l.Check {
		return sdk.Action{Kind: sdk.Check}
	}
	return sdk.Action{Kind: sdk.Call}
}

func foldOrCheck(l sdk.Legal) sdk.Action {
	if l.Check {
		return sdk.Action{Kind: sdk.Check}
	}
	return sdk.Action{Kind: sdk.Fold}
}

// raiseTo raises to amount moved into the legal range, or, where no raise
// is open, checks or calls.
func raiseTo(l sdk.Legal, amount int) sdk.Action {
	if !l.CanRaise() {
		return passive(l)
	}
	return sdk.Action{Kind: sdk.Raise, To: min(max(amount, l.MinTo), l.MaxTo)}
}

func shove(l sdk.Legal) sdk.Action {
	if !l.CanRaise() {
		return passive(l)
	}
	return sdk.Action{Kind: sdk.Raise, To: l.MaxTo}
}

func clamp01(x float64) float64 { return math.Min(math.Max(x, 0), 1) }

func (b *Bot) callAllIn(v view, l sdk.Legal, rng *rand.Rand) sdk.Action {
	a := *b.cfg.AllIn
	size := math.Log(math.Max(float64(v.toCall)/float64(v.bb), 0.5) / 20)
	if v.round == sdk.Preflop {
		if preflopPercentile(v.hole) >= clamp01(a.PreT0+a.PreK*size) {
			return passive(l)
		}
		return foldOrCheck(l)
	}
	if equityRandom(v.hole, v.board, 1, 200, rng) >= clamp01(a.PostE0+a.PostK*size) {
		return passive(l)
	}
	return foldOrCheck(l)
}

func (b *Bot) preflop(v view, l sdk.Legal, rng *rand.Rand) sdk.Action {
	c := b.cfg
	str := preflopPercentile(v.hole) // 1 is aces
	thr := c.PreflopTightness        // it plays hands above this percentile
	if c.PositionAware && v.dealt > 2 {
		// 0 first to act, 1 on the button; the blinds count as halfway.
		late := 1 - float64(v.toButton)/float64(v.dealt-1)
		if v.toButton >= v.dealt-2 {
			late = 0.5
		}
		thr -= 0.25 * late * thr
	}
	curBet := v.bet + v.toCall
	if c.StackAware && float64(v.effStack) <= c.ShoveThresholdBB*float64(v.bb) {
		if str >= thr {
			return shove(l)
		}
		return foldOrCheck(l)
	}
	if v.raises == 0 { // unopened, or limped
		if str >= thr {
			if rng.Float64() < 0.1+0.9*c.Aggression {
				return raiseTo(l, int(2.5*float64(v.bb))+curBet-v.bb)
			}
			return passive(l)
		}
		if v.toCall == 0 {
			return sdk.Action{Kind: sdk.Check}
		}
		if rng.Float64() < c.BluffFrequency*0.5 {
			return raiseTo(l, int(2.5*float64(v.bb)))
		}
		return sdk.Action{Kind: sdk.Fold}
	}
	// Facing a raise.
	valueRaise := str >= 1-(1-thr)*0.3 // the top 30 % of what it plays
	if str >= 0.985 || valueRaise && rng.Float64() < 0.4+0.6*c.Aggression {
		return raiseTo(l, 3*curBet)
	}
	if str >= thr+(1-thr)*0.25*float64(v.raises) || c.Aggression < 0.2 && str >= thr {
		if rng.Float64() < c.ThreeBetFrequency {
			return raiseTo(l, 3*curBet)
		}
		return passive(l)
	}
	if rng.Float64() < c.ThreeBetFrequency*c.BluffFrequency {
		return raiseTo(l, 3*curBet)
	}
	return foldOrCheck(l)
}

func (b *Bot) postflop(v view, l sdk.Legal, rng *rand.Rand) sdk.Action {
	c := b.cfg
	made, draw := handLevel(v.hole, v.board)
	st := c.Streets[streetNames[v.round-sdk.Flop]]
	bet := int(st.BetSize * float64(v.pot))
	loose := 1 - c.PreflopTightness
	if v.toCall == 0 {
		switch {
		case made >= levelSet && c.TrapMode && rng.Float64() < 0.5:
			return sdk.Action{Kind: sdk.Check}
		case made >= levelTopPair && rng.Float64() < 0.3+0.7*c.Aggression:
			return raiseTo(l, bet)
		case v.aggressor && rng.Float64() < st.CbetFrequency:
			return raiseTo(l, bet)
		case (draw || made == levelNothing) && rng.Float64() < c.BluffFrequency:
			return raiseTo(l, bet)
		}
		return sdk.Action{Kind: sdk.Check}
	}
	odds := float64(v.toCall) / float64(v.pot+v.toCall)
	curBet := v.bet + v.toCall
	switch {
	case made >= levelSet:
		if !c.TrapMode && rng.Float64() < c.Aggression {
			return raiseTo(l, 3*curBet)
		}
		return passive(l)
	case made >= levelTopPair:
		if made == levelOverpair && rng.Float64() < 0.3*c.Aggression {
			return raiseTo(l, 3*curBet)
		}
		if odds < 0.30+0.25*loose {
			return passive(l)
		}
	case made == levelWeakPair:
		if odds < 0.20+0.35*loose {
			return passive(l)
		}
	case draw:
		if rng.Float64() < c.BluffFrequency*0.5 {
			return raiseTo(l, 3*curBet)
		}
		if odds < 0.25+0.2*loose {
			return passive(l)
		}
	default:
		if rng.Float64() < c.BluffFrequency*0.2 {
			return raiseTo(l, 3*curBet)
		}
		if rng.Float64() < loose-0.55 { // only very loose players float with nothing
			return passive(l)
		}
	}
	return sdk.Action{Kind: sdk.Fold}
}

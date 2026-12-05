package nn

import (
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Bot plays the net: it samples each move from the net's distribution
// over the legal menu entries, with the seat's random source.
type Bot struct {
	net *Net
	obs Obs
}

// New is the bot that plays net.
func New(net *Net) *Bot { return &Bot{net: net} }

// Act is the sdk.Bot move.
func (b *Bot) Act(s sdk.State) sdk.Action { return b.Decide(s, s.Rand) }

// Decide is the move for s, its one draw from rng.
func (b *Bot) Decide(s sdk.State, rng *rand.Rand) sdk.Action {
	mustFit(s)
	t := read(s)
	t.capStacks()
	mask := t.encode(&b.obs)
	var logits [NActions]float32
	b.net.Logits(&b.obs, &logits)
	return t.action(pick(&logits, mask, rng.Float64()))
}

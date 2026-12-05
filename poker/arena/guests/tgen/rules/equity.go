package rules

import (
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// equityRandom is hole's showdown share on board against n hands dealt
// at random from the unseen cards, the board run out at random: a Monte
// Carlo over samples deals drawn from rng.
func equityRandom(hole [2]sdk.Card, board []sdk.Card, n, samples int, rng *rand.Rand) float64 {
	var used [52]bool
	used[hole[0]], used[hole[1]] = true, true
	for _, c := range board {
		used[c] = true
	}
	deck := make([]sdk.Card, 0, 52)
	for c := range sdk.Card(52) {
		if !used[c] {
			deck = append(deck, c)
		}
	}
	need := 5 - len(board)
	cards := make([]sdk.Card, 7)
	full := make([]sdk.Card, 5)
	copy(full, board)
	sum := 0.0
	for range samples {
		k := need + 2*n
		for i := range k { // shuffle only the cards this deal uses
			j := i + rng.IntN(len(deck)-i)
			deck[i], deck[j] = deck[j], deck[i]
		}
		copy(full[len(board):], deck[:need])
		cards[0], cards[1] = hole[0], hole[1]
		copy(cards[2:], full)
		mine := strength(cards)
		ties, beaten := 1, false
		for o := 0; o < n && !beaten; o++ {
			cards[0], cards[1] = deck[need+2*o], deck[need+2*o+1]
			switch s := strength(cards); {
			case s > mine:
				beaten = true
			case s == mine:
				ties++
			}
		}
		if !beaten {
			sum += 1 / float64(ties)
		}
	}
	return sum / float64(samples)
}

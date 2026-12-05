package rules

import (
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

const rankChars = "23456789TJQKA"

// className is a starting hand's class: "AA", "AKs", "AKo".
func className(a, b sdk.Card) string {
	ra, rb := a.Rank(), b.Rank()
	if ra < rb {
		ra, rb = rb, ra
	}
	name := string([]byte{rankChars[ra], rankChars[rb]})
	switch {
	case ra == rb:
	case a.Suit() == b.Suit():
		name += "s"
	default:
		name += "o"
	}
	return name
}

// combos is how many of the 1,326 starting hands are in a class.
func combos(name string) int {
	switch {
	case name[0] == name[1]:
		return 6
	case name[2] == 's':
		return 4
	}
	return 12
}

// percentile is each class's place among all 1,326 starting hands, 1 for
// the best: the share of hands in weaker classes plus half its own.
var percentile = func() map[string]float64 {
	p := make(map[string]float64, len(classOrder))
	below := 0
	for _, name := range classOrder {
		c := combos(name)
		p[name] = (float64(below) + float64(c)/2) / 1326
		below += c
	}
	return p
}()

// preflopPercentile is a starting hand's percentile (1 is aces).
func preflopPercentile(hole [2]sdk.Card) float64 { return percentile[className(hole[0], hole[1])] }

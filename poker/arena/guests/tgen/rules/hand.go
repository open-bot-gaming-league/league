package rules

import (
	"math/bits"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Hand categories, weakest first.
const (
	highCard = iota
	onePair
	twoPair
	trips
	straight
	flush
	fullHouse
	quads
	straightFlush
)

// strength scores the best five of cs (any count up to 7: fewer than five
// cards score on what is there). Higher wins and equal ties. Layout: the
// category in bits 20 and up, then up to five 4-bit rank slots, most
// significant first, each holding rank+1 so that an empty slot is 0.
func strength(cs []sdk.Card) uint32 {
	var counts [13]int
	var suitMask [4]uint32
	var rankMask uint32
	for _, c := range cs {
		r := c.Rank()
		counts[r]++
		suitMask[c.Suit()] |= 1 << r
		rankMask |= 1 << r
	}
	for _, m := range suitMask {
		if bits.OnesCount32(m) >= 5 {
			if hi := straightHigh(m); hi >= 0 {
				return score(straightFlush, hi)
			}
			return score(flush, highest(m, 5)...)
		}
	}
	quad, trip1, trip2, pair1, pair2 := -1, -1, -1, -1, -1
	for r := 12; r >= 0; r-- {
		switch counts[r] {
		case 4:
			if quad < 0 {
				quad = r
			}
		case 3:
			if trip1 < 0 {
				trip1 = r
			} else if trip2 < 0 {
				trip2 = r
			}
		case 2:
			if pair1 < 0 {
				pair1 = r
			} else if pair2 < 0 {
				pair2 = r
			}
		}
	}
	without := func(ranks ...int) uint32 {
		m := rankMask
		for _, r := range ranks {
			m &^= 1 << r
		}
		return m
	}
	switch {
	case quad >= 0:
		return score(quads, append([]int{quad}, highest(without(quad), 1)...)...)
	case trip1 >= 0 && (trip2 >= 0 || pair1 >= 0):
		return score(fullHouse, trip1, max(trip2, pair1))
	}
	if hi := straightHigh(rankMask); hi >= 0 {
		return score(straight, hi)
	}
	switch {
	case trip1 >= 0:
		return score(trips, append([]int{trip1}, highest(without(trip1), 2)...)...)
	case pair2 >= 0:
		return score(twoPair, append([]int{pair1, pair2}, highest(without(pair1, pair2), 1)...)...)
	case pair1 >= 0:
		return score(onePair, append([]int{pair1}, highest(without(pair1), 3)...)...)
	}
	return score(highCard, highest(rankMask, 5)...)
}

func category(s uint32) int { return int(s >> 20) }

func score(cat int, ranks ...int) uint32 {
	s := uint32(cat) << 20
	for i, r := range ranks {
		s |= uint32(r+1) << (16 - 4*i)
	}
	return s
}

// highest is the top n ranks set in mask, best first.
func highest(mask uint32, n int) []int {
	var out []int
	for r := 12; r >= 0 && len(out) < n; r-- {
		if mask&(1<<r) != 0 {
			out = append(out, r)
		}
	}
	return out
}

// straightHigh is the top rank of the best straight in a rank mask, or
// -1. The wheel (A-2-3-4-5) tops out at the five, rank 3.
func straightHigh(mask uint32) int {
	for hi := 12; hi >= 4; hi-- {
		if run := uint32(0x1f) << (hi - 4); mask&run == run {
			return hi
		}
	}
	if wheel := uint32(1<<12 | 0xf); mask&wheel == wheel {
		return 3
	}
	return -1
}

// Hand levels: how good the made hand is, counting only what the hole
// cards add to the board.
const (
	levelNothing   = 0
	levelBoardPair = 1 // the pair, trips or two pair is the board's
	levelWeakPair  = 2
	levelTopPair   = 3
	levelOverpair  = 4 // or two pair with a hole card in it
	levelSet       = 5 // trips or a set with a hole card in it
	levelStraight  = 6 // a straight or better
)

// handLevel grades hole on board (3 to 5 cards), and reports a draw: four
// to a flush with a hole card of the suit, or at least two ranks that
// would complete a straight, before the river.
func handLevel(hole [2]sdk.Card, board []sdk.Card) (level int, draw bool) {
	all := append([]sdk.Card{hole[0], hole[1]}, board...)
	s, sb := strength(all), strength(board)
	cat, bcat := category(s), category(sb)
	if s == sb {
		cat = highCard // the board plays
	}
	switch {
	case cat >= straight:
		level = levelStraight
	case cat == trips && bcat < trips:
		level = levelSet
	case cat == trips:
		level = levelBoardPair
	case cat == twoPair && bcat < twoPair:
		level = levelOverpair
	case cat == twoPair, cat == onePair && bcat == onePair:
		level = levelBoardPair
	case cat == onePair:
		pair := int(s>>16)&0xf - 1
		top := -1
		for _, c := range board {
			top = max(top, c.Rank())
		}
		switch {
		case hole[0].Rank() == hole[1].Rank() && pair > top:
			level = levelOverpair
		case pair == top:
			level = levelTopPair
		default:
			level = levelWeakPair
		}
	}
	if len(board) < 5 {
		for suit := range 4 {
			n := 0
			for _, c := range all {
				if c.Suit() == suit {
					n++
				}
			}
			if n == 4 && (hole[0].Suit() == suit || hole[1].Suit() == suit) {
				draw = true
			}
		}
		var mask uint32
		for _, c := range all {
			mask |= 1 << c.Rank()
		}
		outs := 0
		for r := range 13 {
			if mask&(1<<r) == 0 && straightHigh(mask|1<<r) >= 0 && straightHigh(mask) < 0 {
				outs++
			}
		}
		draw = draw || outs >= 2
	}
	return level, draw
}

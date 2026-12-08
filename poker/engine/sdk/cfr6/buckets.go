package cfr6

import (
	"sort"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Hand buckets after the flop, computed from the cards: no table file.
//
// HS is the hand's equity against one uniformly random opponent hand on
// the board as it stands (no cards to come), exact over every opponent
// hole pair that the hero's cards and the board leave possible: wins plus
// half the ties, over the pairs. On the flop and turn it is paired with a
// draw class, so a flush draw and a dry ace-high don't share a bucket.

// HSFunc returns HS for hole on board. The trainer passes a cached one
// (a Board's strengths serve all six seats); nil means compute it here.
type HSFunc func(hole [2]sdk.Card, board []sdk.Card) float64

var (
	flopTurnEdges = []float64{.35, .5, .6, .7, .8, .88, .94}                    // 8 HS bins
	riverEdges    = []float64{.2, .35, .5, .6, .7, .78, .85, .9, .94, .97, .99} // 12 HS bins
)

// Bucket counts per round (index = sdk.Round).
var NumBuckets = [4]int{169, 8 * 4, 8 * 4, 12}

// Bucket is the postflop bucket of hole on board (3 to 5 cards).
func Bucket(hole [2]sdk.Card, board []sdk.Card, hs HSFunc) int {
	if hs == nil {
		hs = HS
	}
	v := hs(hole, board)
	if len(board) == 5 {
		return bin(v, riverEdges)
	}
	return bin(v, flopTurnEdges)*4 + drawClass(hole, board)
}

func bin(v float64, edges []float64) int { return sort.SearchFloat64s(edges, v+1e-12) }

// HS computes the strength from scratch: one evaluation per opponent pair.
func HS(hole [2]sdk.Card, board []sdk.Card) float64 {
	return NewBoard(board).HS(hole)
}

// Board holds the showdown strength of every hole pair on one board, so
// the HS of all six seats costs one pass over the 1,326 pairs.
type Board struct {
	used     uint64
	strength [1326]uint32 // 0 for pairs touching the board
}

// pairs lists the 1,326 hole pairs, (a, b) with a < b.
var pairs = func() (p [1326][2]sdk.Card) {
	i := 0
	for a := 0; a < 52; a++ {
		for b := a + 1; b < 52; b++ {
			p[i] = [2]sdk.Card{sdk.Card(a), sdk.Card(b)}
			i++
		}
	}
	return
}()

// NewBoard evaluates every hole pair on board.
func NewBoard(board []sdk.Card) *Board {
	bd := &Board{}
	for _, c := range board {
		bd.used |= 1 << c
	}
	for i, p := range pairs {
		if bd.used&(1<<p[0]|1<<p[1]) != 0 {
			continue
		}
		bd.strength[i] = sdk.Strength(p[:], board)
	}
	return bd
}

func pairIndex(a, b sdk.Card) int {
	if a > b {
		a, b = b, a
	}
	// pairs before first card a: sum over x < a of (51 - x)
	return int(a)*(103-int(a))/2 + int(b) - int(a) - 1
}

// HS is hole's equity against a random hand on the board.
func (bd *Board) HS(hole [2]sdk.Card) float64 {
	me := bd.strength[pairIndex(hole[0], hole[1])]
	block := bd.used | 1<<hole[0] | 1<<hole[1]
	var win2, n int
	for i, p := range pairs {
		if block&(1<<p[0]|1<<p[1]) != 0 {
			continue
		}
		n++
		switch s := bd.strength[i]; {
		case me > s:
			win2 += 2
		case me == s:
			win2++
		}
	}
	return float64(win2) / float64(2*n)
}

// drawClass: 0 none, 1 straight draw, 2 flush draw, 3 both. A draw needs
// a hole card in it and must not be made already.
func drawClass(hole [2]sdk.Card, board []sdk.Card) int {
	cards := append([]sdk.Card{hole[0], hole[1]}, board...)
	d := 0
	if straightDraw(cards) && !straightDraw(board) && !madeStraight(cards) {
		d |= 1
	}
	var suits [4]int
	for _, c := range cards {
		suits[c.Suit()]++
	}
	for s, n := range suits {
		if n == 4 && (hole[0].Suit() == s || hole[1].Suit() == s) {
			d |= 2
		}
	}
	return d
}

// rankMask has bit r for each rank present, and bit -1 (as 13) for the
// ace playing low: bit 0 is the wheel's ace.
func rankMask(cards []sdk.Card) uint16 {
	var m uint16
	for _, c := range cards {
		m |= 1 << (c.Rank() + 1)
	}
	if m&(1<<13) != 0 {
		m |= 1
	}
	return m
}

func hasRun(m uint16) bool {
	for lo := 0; lo <= 9; lo++ {
		if m>>lo&0x1F == 0x1F {
			return true
		}
	}
	return false
}

func madeStraight(cards []sdk.Card) bool { return hasRun(rankMask(cards)) }

// straightDraw: at least two different ranks would complete a straight
// (an open-ender or a double gutshot).
func straightDraw(cards []sdk.Card) bool {
	m := rankMask(cards)
	outs := 0
	for r := 0; r < 13; r++ {
		add := uint16(1) << (r + 1)
		if r == 12 {
			add |= 1
		}
		if m&add == 0 && hasRun(m|add) {
			outs++
		}
	}
	return outs >= 2
}

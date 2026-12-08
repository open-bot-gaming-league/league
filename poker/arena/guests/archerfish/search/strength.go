package search

import (
	"math"
	"math/bits"
	"math/rand/v2"
	"slices"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// hands ranks a seat's hole cards against every other holding the way
// the search's opponents use it: as a percentile, 0 the weakest hand there
// could be, 1 the strongest. Before the flop it is the hand's equity
// against one random hand, ranked over all 1,326 starting hands. After it,
// it is a rough made-hand-and-draw score (score), ranked among the scores
// of random hands on random boards of the same size. The tables are built
// once, when the bot starts.
type hands struct {
	pre  [169]float64 // percentile by starting-hand class
	post [3][]float64 // sorted scores of random hands on random flops, turns, rivers
}

// handClass numbers the 169 starting hands: pairs, suited, offsuit.
func handClass(h [2]sdk.Card) int {
	a, b := h[0].Rank(), h[1].Rank()
	if a < b {
		a, b = b, a
	}
	switch {
	case a == b:
		return a
	case h[0].Suit() == h[1].Suit():
		return 13 + a*(a-1)/2 + b
	}
	return 13 + 78 + a*(a-1)/2 + b
}

func newHands(r *rand.Rand) *hands {
	t := &hands{}
	// Equity of each class against a random hand, from one example hand.
	var eq [169]float64
	var combos [169]float64
	deck := make([]sdk.Card, 52)
	for a := 0; a < 52; a++ {
		for b := a + 1; b < 52; b++ {
			combos[handClass([2]sdk.Card{sdk.Card(a), sdk.Card(b)})]++
		}
	}
	const samples = 400
	for a := 0; a < 52; a++ {
		for b := a + 1; b < 52; b++ {
			h := [2]sdk.Card{sdk.Card(a), sdk.Card(b)}
			k := handClass(h)
			if eq[k] != 0 {
				continue
			}
			n := 0
			for c := 0; c < 52; c++ {
				if c != a && c != b {
					deck[n] = sdk.Card(c)
					n++
				}
			}
			won := 0.0
			var cs [7]sdk.Card
			for range samples {
				for i := range 7 {
					j := i + r.IntN(n-i)
					deck[i], deck[j] = deck[j], deck[i]
				}
				copy(cs[2:], deck[2:7])
				cs[0], cs[1] = h[0], h[1]
				me := sdk.Strength(cs[:2], cs[2:])
				cs[0], cs[1] = deck[0], deck[1]
				them := sdk.Strength(cs[:2], cs[2:])
				switch {
				case me > them:
					won++
				case me == them:
					won += 0.5
				}
			}
			eq[k] = won / samples
		}
	}
	for k := range eq {
		below := 0.0
		for j := range eq {
			if eq[j] < eq[k] {
				below += combos[j]
			}
		}
		t.pre[k] = (below + combos[k]/2) / 1326
	}
	for round := range t.post {
		const n = 3000
		xs := make([]float64, n)
		for i := range xs {
			for c := range 7 {
				j := c + r.IntN(52-c)
				deck[c], deck[j] = deck[j], deck[c]
			}
			xs[i] = score([2]sdk.Card{deck[0], deck[1]}, deck[2:5+round])
		}
		slices.Sort(xs)
		t.post[round] = xs
	}
	return t
}

// pct is the percentile of hole on board (none, or 3 to 5 cards).
func (t *hands) pct(hole [2]sdk.Card, board []sdk.Card) float64 {
	if len(board) == 0 {
		return t.pre[handClass(hole)]
	}
	xs := t.post[len(board)-3]
	s := score(hole, board)
	lo, _ := slices.BinarySearch(xs, s)
	hi := lo
	for hi < len(xs) && xs[hi] == s {
		hi++
	}
	return (float64(lo) + float64(hi-lo)/2) / float64(len(xs))
}

// score is a quick strength for hole on a board of 3 to 5 cards, higher
// better: the made hand (pairs placed against the board's ranks, so top
// pair beats a pair on the board), plus something for a flush or an
// open-ended straight draw while cards are to come.
func score(hole [2]sdk.Card, board []sdk.Card) float64 {
	var cs [7]sdk.Card
	cs[0], cs[1] = hole[0], hole[1]
	n := 2 + copy(cs[2:], board)
	cat := sdk.Category(sdk.Strength(cs[:2], cs[2:n]) >> 26)
	var boardRanks, holeRanks uint32
	var count [13]int
	for _, c := range board {
		boardRanks |= 1 << c.Rank()
		count[c.Rank()]++
	}
	for _, c := range hole {
		holeRanks |= 1 << c.Rank()
		count[c.Rank()]++
	}
	top := bits.Len32(boardRanks) - 1
	hi := max(hole[0].Rank(), hole[1].Rank())
	var s float64
	switch {
	case cat >= sdk.Straight:
		s = 0.86 + 0.02*float64(cat-sdk.Straight)
	case cat == sdk.Trips:
		s = 0.8
	case cat == sdk.TwoPair:
		mine := 0
		for r := range 13 {
			if count[r] >= 2 && holeRanks&(1<<r) != 0 {
				mine++
			}
		}
		s = [...]float64{0.3, 0.62, 0.74}[mine]
	case cat == sdk.Pair:
		pr := -1
		for r := range 13 {
			if count[r] >= 2 {
				pr = r
			}
		}
		switch {
		case holeRanks&(1<<pr) == 0: // the board's pair
			s = 0.1 + 0.15*float64(hi)/12
		case hole[0].Rank() == hole[1].Rank() && pr > top:
			s = 0.66
		case pr == top:
			s = 0.52 + 0.08*float64(min(hole[0].Rank(), hole[1].Rank())+max(hole[0].Rank(), hole[1].Rank())-pr)/12
		case hole[0].Rank() == hole[1].Rank():
			s = 0.36
		case bits.OnesCount32(boardRanks>>(pr+1)) >= 2: // below two board ranks or more
			s = 0.34
		default:
			s = 0.42
		}
	default:
		s = 0.05 + 0.15*float64(hi)/12
	}
	if len(board) < 5 && cat < sdk.Straight {
		var suit [4]int
		for _, c := range cs[:n] {
			suit[c.Suit()]++
		}
		for _, c := range hole {
			if suit[c.Suit()] == 4 {
				s += 0.16
				break
			}
		}
		all := boardRanks | holeRanks
		all = all<<1 | all>>12&1
		run := all & (all >> 1) & (all >> 2) & (all >> 3)
		if run != 0 && (holeRanks<<1|holeRanks>>12&1)&(run|run<<1|run<<2|run<<3) != 0 {
			s += 0.1
		}
	}
	return math.Min(s, 0.98)
}

// boardSize is the board cards dealt in a round.
func boardSize(round int) int { return [...]int{0, 3, 4, 5, 5}[round] }

// sharp is how closely a card-aware opponent's move follows its hand: at
// sharp 12 a hand at the fold line folds half the time, one a tenth of
// the range above it about a quarter.
const sharp = 12

func sigmoid(x float64) float64 { return 1 / (1 + math.Exp(-x)) }

// tilt turns an opponent's frequencies p into its chances with a hand at
// percentile u: it folds its weakest hands, bets or raises its strongest,
// and calls with the rest, as often overall as p says.
func tilt(p [oppMoves]float64, u float64) [oppMoves]float64 {
	var q [oppMoves]float64
	if p[oppFold] > 0 {
		q[oppFold] = sigmoid(sharp * (p[oppFold] - u))
	}
	if p[oppRaise] > 0 {
		q[oppRaise] = sigmoid(sharp * (u - (1 - p[oppRaise])))
	}
	q[oppCall] = max(0, 1-q[oppFold]-q[oppRaise])
	t := q[0] + q[1] + q[2]
	for k := range q {
		q[k] /= t
	}
	return q
}

package search

import (
	"math"
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The search's own moves: a fold, a check or call, and bets or raises of
// half the pot, the pot, and all-in. maxRaises caps the bets and raises of
// one round inside the search, so lines stay finite.
const (
	maxKids   = 5
	maxRaises = 3
	maxNodes  = 1 << 19
)

var raiseFracs = [...]float64{0.5, 1}

// move is one of a seat's moves in the search: Kind Fold, Call (a check
// when there is nothing to call) or Raise to To.
type move struct {
	kind sdk.Kind
	to   int
}

// moves lists the search's moves for seat i in g.
func moves(g *game, i int, out *[maxKids]move) int {
	n := 0
	if g.facing(i) {
		out[n] = move{kind: sdk.Fold}
		n++
	}
	out[n] = move{kind: sdk.Call}
	n++
	if g.raises < maxRaises && g.canRaise(i) {
		last := 0
		for _, f := range raiseFracs {
			if to := g.raiseTo(i, f); to > last {
				out[n] = move{kind: sdk.Raise, to: to}
				n, last = n+1, to
			}
		}
		if all := g.in[i] + g.stack[i]; all > last {
			out[n] = move{kind: sdk.Raise, to: all}
			n++
		}
	}
	return n
}

func (g *game) play(i int, m move) {
	switch m.kind {
	case sdk.Fold:
		g.fold(i)
	case sdk.Call:
		g.call(i)
	default:
		g.raise(i, m.to)
	}
}

// node is a place in the search's tree: a line of public moves from the
// root. Its kids are the lines one move longer, by move index (the hero's
// moves) or by oppFold/oppCall/oppRaise (an opponent's); 0 is none.
type node struct {
	visits int32
	value  float64 // the sum of the hero's results through here, in chips
	kids   [maxKids]int32
}

// searcher is the bot's working memory, kept between decisions.
type searcher struct {
	tree  []node
	model *model
	rng   *rand.Rand
	// hands, if set, makes opponents card-aware: their moves follow their
	// cards (tilt), and the cards dealt them fit the moves they have made
	// this hand (past).
	hands *hands
	past  [MaxSeats][]pastMove
}

// pastMove is a move an opponent made earlier in the hand: its chances,
// card-blind, then, and which it took.
type pastMove struct {
	board int // board cards out then
	p     [oppMoves]float64
	took  int
}

// search plays iterations of Monte Carlo tree search from root, whose
// actor is hero, the cards in unseen dealt at random each time, and
// returns the most visited of the hero's moves there. more is asked
// between iterations whether to keep going.
func (s *searcher) search(root *game, hero int, unseen []sdk.Card, more func(iter int) bool) (best move, visits []int32) {
	s.tree = append(s.tree[:0], node{}, node{}) // 0 is "none"; 1 the root
	var rootMoves [maxKids]move
	nm := moves(root, hero, &rootMoves)
	if nm == 1 {
		return rootMoves[0], []int32{0}
	}
	explore := 0.7 * float64(root.pot()+root.toCall(hero)+root.bb)
	deck := make([]sdk.Card, len(unseen))
	var path [256]int32
	for iter := 0; more(iter); iter++ {
		g := *root
		s.deal(&g, hero, unseen, deck)
		depth, cur := 0, int32(1)
		path[depth] = cur
		for !g.over() {
			i := g.actor
			var k int
			if i == hero {
				if s.tree[cur].visits == 0 && cur != 1 {
					break // a new line: play it out by the default policy
				}
				var ms [maxKids]move
				n := moves(&g, i, &ms)
				k = s.pick(cur, n, explore)
				g.play(i, ms[k])
			} else {
				k = s.oppMove(&g, i, true)
			}
			kid := s.tree[cur].kids[k]
			if kid == 0 {
				if len(s.tree) >= maxNodes {
					break
				}
				kid = int32(len(s.tree))
				s.tree = append(s.tree, node{})
				s.tree[cur].kids[k] = kid
			}
			cur = kid
			if depth+1 < len(path) {
				depth++
				path[depth] = cur
			}
		}
		s.rollout(&g, hero)
		r := float64(g.won(hero) - (g.put[hero] - root.put[hero]))
		for _, x := range path[:depth+1] {
			s.tree[x].visits++
			s.tree[x].value += r
		}
	}
	visits = make([]int32, nm)
	b := 0 // with no visits at all, check or call
	if rootMoves[0].kind == sdk.Fold {
		b = 1
	}
	for k := 0; k < nm; k++ {
		if kid := s.tree[1].kids[k]; kid != 0 {
			visits[k] = s.tree[kid].visits
		}
		if visits[k] > visits[b] {
			b = k
		}
	}
	return rootMoves[b], visits
}

// pick is UCB1's choice among the n moves at node cur: any not yet tried
// first, then the best mean plus an exploration bonus.
func (s *searcher) pick(cur int32, n int, explore float64) int {
	nd := &s.tree[cur]
	logN := math.Log(float64(nd.visits + 1))
	best, bestK := math.Inf(-1), 0
	for k := 0; k < n; k++ {
		kid := nd.kids[k]
		if kid == 0 || s.tree[kid].visits == 0 {
			return k
		}
		c := &s.tree[kid]
		v := c.value/float64(c.visits) + explore*math.Sqrt(logN/float64(c.visits))
		if v > best {
			best, bestK = v, k
		}
	}
	return bestK
}

// oppMove plays an opponent's move drawn from the model, and returns which.
func (s *searcher) oppMove(g *game, i int, raise bool) int {
	p := s.model.odds(g, i, raise && g.raises < maxRaises)
	if s.hands != nil {
		p = tilt(p, s.hands.pct(g.hole[i], g.board[:boardSize(g.round)]))
	}
	x := s.rng.Float64()
	k := oppCall
	switch {
	case x < p[oppFold]:
		k = oppFold
	case x >= p[oppFold]+p[oppCall]:
		k = oppRaise
	}
	switch k {
	case oppFold:
		g.fold(i)
	case oppCall:
		g.call(i)
	default:
		g.raise(i, g.raiseTo(i, 0.75))
	}
	return k
}

// rollout plays g to the end by the default policy: the hero checks or
// calls, the others fold, check or call as often as the model says, and
// no one raises.
func (s *searcher) rollout(g *game, hero int) {
	for !g.over() {
		if i := g.actor; i == hero {
			g.call(i)
		} else {
			s.oppMove(g, i, false)
		}
	}
}

// deal gives every live opponent two cards and fills the board, drawn
// from unseen (deck is scratch of the same length).
func (s *searcher) deal(g *game, hero int, unseen, deck []sdk.Card) {
	copy(deck, unseen)
	k := 0
	draw := func() sdk.Card {
		j := k + s.rng.IntN(len(deck)-k)
		deck[k], deck[j] = deck[j], deck[k]
		k++
		return deck[k-1]
	}
	for i := 0; i < g.n; i++ {
		if i == hero || !g.live(i) {
			continue
		}
		g.hole[i] = [2]sdk.Card{draw(), draw()}
		// Card-aware: draw again, up to a limit, until the hand fits the
		// seat's moves so far (each kept with the chance a hand like it
		// would have made them).
		for try := 0; s.hands != nil && try < maxRedeals && !s.fits(g, i); try++ {
			k -= 2
			g.hole[i] = [2]sdk.Card{draw(), draw()}
		}
	}
	for b := g.dealt; b < 5; b++ {
		g.board[b] = draw()
	}
}

// maxRedeals bounds the draws for an opponent's hand that fits its moves.
const maxRedeals = 24

// fits draws whether to keep seat i's dealt hand: with the chance that a
// hand at its percentile made the moves it has made this hand.
func (s *searcher) fits(g *game, i int) bool {
	w := 1.0
	for _, pm := range s.past[i] {
		w *= tilt(pm.p, s.hands.pct(g.hole[i], g.board[:pm.board]))[pm.took]
	}
	return s.rng.Float64() < w
}

package search

import "github.com/open-bot-gaming-league/league/poker/engine/sdk"

// MaxSeats is the most chairs a game holds: the league's ring tables have
// up to nine.
const MaxSeats = 9

// game is a hand as the search plays it forward: every seat's cards are
// known (the search deals the ones the bot cannot see), and the betting
// follows the league's no-limit rules closely enough to price lines,
// though only the root's moves are ever played at a real table (they are
// built from State.Legal). It is a plain value: copying it copies the hand.
type game struct {
	n        int
	bb       int
	stack    [MaxSeats]int
	in       [MaxSeats]int // chips put in this round
	put      [MaxSeats]int // chips put in this hand
	folded   [MaxSeats]bool
	faced    [MaxSeats]int // the bet a seat last acted at; -1 if it has not acted since the betting last opened (as the engine's)
	hole     [MaxSeats][2]sdk.Card
	board    [5]sdk.Card // the whole board, dealt or not
	round    int         // 0 preflop .. 3 river; 4 once the hand is over
	actor    int         // seat to act; -1 once no one can
	bet      int         // the most any seat has in this round
	minRaise int         // the size a full raise adds
	raises   int         // bets and raises made in this round
	button   int
	dealt    int // board cards known at the root
}

func (g *game) live(i int) bool   { return !g.folded[i] }
func (g *game) canAct(i int) bool { return !g.folded[i] && g.stack[i] > 0 }

// facing reports whether seat i has chips to call.
func (g *game) facing(i int) bool { return g.in[i] < g.bet }

// toCall is what a call adds for seat i.
func (g *game) toCall(i int) int { return min(g.bet-g.in[i], g.stack[i]) }

// pot is every chip put in.
func (g *game) pot() int {
	p := 0
	for i := 0; i < g.n; i++ {
		p += g.put[i]
	}
	return p
}

// canRaise reports whether seat i can bet or raise, by the engine's rule:
// the betting is open to it (it has not acted since it last opened, or
// the bets since add up to a full raise; a short all-in alone reopens
// nothing), it has chips past a call, and someone else could still answer.
func (g *game) canRaise(i int) bool {
	if g.faced[i] >= 0 && g.bet-g.faced[i] < g.minRaise {
		return false
	}
	if g.stack[i] <= g.toCall(i) {
		return false
	}
	for j := 0; j < g.n; j++ {
		if j != i && g.canAct(j) {
			return true
		}
	}
	return false
}

// raiseTo is the round total of a bet or raise of frac times the pot after
// calling, moved into the legal range (at least a full raise, at most
// all-in).
func (g *game) raiseTo(i int, frac float64) int {
	call := g.toCall(i)
	to := g.in[i] + call + int(frac*float64(g.pot()+call))
	return g.clampRaise(i, to)
}

func (g *game) clampRaise(i, to int) int {
	lo, hi := g.bet+g.minRaise, g.in[i]+g.stack[i]
	return min(max(to, lo), hi)
}

func (g *game) fold(i int) {
	g.folded[i] = true
	g.faced[i] = g.bet
	g.next(i)
}

func (g *game) call(i int) { // a check when there is nothing to call
	g.pay(i, g.toCall(i))
	g.faced[i] = g.bet
	g.next(i)
}

// raise bets or raises seat i to to, which the caller has moved into the
// legal range (raiseTo, clampRaise) where canRaise allows it.
func (g *game) raise(i, to int) {
	to = min(to, g.in[i]+g.stack[i])
	if to <= g.bet {
		g.call(i)
		return
	}
	if to-g.bet >= g.minRaise {
		g.minRaise = to - g.bet
		for j := 0; j < g.n; j++ {
			g.faced[j] = -1 // a full raise opens the betting to everyone again
		}
	}
	g.bet = to
	g.pay(i, to-g.in[i])
	g.faced[i] = g.bet
	g.raises++
	g.next(i)
}

func (g *game) pay(i, c int) {
	g.stack[i] -= c
	g.in[i] += c
	g.put[i] += c
}

// next finds the seat to act after seat i, ending the round (and dealing
// the next) or the hand as the betting requires.
func (g *game) next(i int) {
	live, movers := 0, 0
	for j := 0; j < g.n; j++ {
		if g.live(j) {
			live++
			if g.canAct(j) {
				movers++
			}
		}
	}
	if live == 1 {
		g.round, g.actor = 4, -1
		return
	}
	for k := 1; k <= g.n; k++ {
		j := (i + k) % g.n
		if g.canAct(j) && (g.faced[j] < 0 || g.in[j] < g.bet) {
			// A lone seat with chips facing no bet has no one to bet into.
			if movers == 1 && g.in[j] >= g.bet {
				break
			}
			g.actor = j
			return
		}
	}
	g.endRound()
}

// endRound starts the next betting round, or runs the board out when at
// most one seat can still bet.
func (g *game) endRound() {
	for {
		g.round++
		if g.round == 4 {
			g.actor = -1
			return
		}
		g.bet, g.minRaise, g.raises = 0, g.bb, 0
		movers := 0
		for j := 0; j < g.n; j++ {
			g.in[j], g.faced[j] = 0, -1
			if g.canAct(j) {
				movers++
			}
		}
		if movers >= 2 {
			g.actor = -1
			g.next(g.button) // the first seat after the button acts first
			return
		}
	}
}

// over reports whether the hand has ended.
func (g *game) over() bool { return g.round == 4 }

// won is what seat hero takes from the pots at the end of the hand, side
// pots included; ties split evenly, and a split's odd chips go to no one
// (the engine gives them out: the search is off by those few chips).
func (g *game) won(hero int) int {
	var str [MaxSeats]uint32
	live := 0
	for i := 0; i < g.n; i++ {
		if g.live(i) {
			live++
		}
	}
	if live == 1 {
		if g.live(hero) {
			return g.pot()
		}
		return 0
	}
	if g.folded[hero] {
		return 0
	}
	var cs [7]sdk.Card
	copy(cs[2:], g.board[:])
	for i := 0; i < g.n; i++ {
		if g.live(i) {
			cs[0], cs[1] = g.hole[i][0], g.hole[i][1]
			str[i] = sdk.Strength(cs[:2], cs[2:])
		}
	}
	// Pots in layers: each layer is capped by the smallest live put still
	// above the last cap.
	take, done := 0, 0
	for {
		level := -1
		for i := 0; i < g.n; i++ {
			if g.live(i) && g.put[i] > done && (level < 0 || g.put[i] < level) {
				level = g.put[i]
			}
		}
		if level < 0 {
			break
		}
		layer := 0
		var best uint32
		winners, heroIn := 0, false
		for i := 0; i < g.n; i++ {
			layer += min(g.put[i], level) - min(g.put[i], done)
			if g.live(i) && g.put[i] >= level {
				switch {
				case str[i] > best || winners == 0:
					best, winners, heroIn = str[i], 1, i == hero
				case str[i] == best:
					winners++
					heroIn = heroIn || i == hero
				}
			}
		}
		if heroIn {
			take += layer / winners
		}
		done = level
	}
	return take
}

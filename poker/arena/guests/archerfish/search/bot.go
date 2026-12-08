// Package search is Archerfish, a six-max bot that decides by Monte Carlo
// tree search: at every decision with more than one move, before the flop
// too, it plays the hand forward many times from where it stands, the
// cards it cannot see dealt at random each time, sends more of those tries
// to the moves doing best (UCB1), and plays the move it tried most. Its
// opponents in those lines fold, call and raise as often as each chair
// has been seen to this session, folding their weakest hands and raising
// their strongest (Config.CardAware, the league's configuration).
package search

import (
	"math/rand/v2"
	"time"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Config sets how long the bot thinks.
type Config struct {
	// Iterations, if above 0, is how many lines every decision plays,
	// whatever they cost: for tests and measurement.
	Iterations int
	// Fuel is the fuel rule a decision keeps to when Iterations is 0. In
	// the league's sandbox the bot's clock is the fuel it has used (a
	// nanosecond per unit), which is how it counts.
	Fuel Fuel
	// CardAware makes the search's opponents play their cards: they fold
	// their weakest hands and raise their strongest, and the hands dealt
	// them fit what they have done this hand. Without it they fold, call
	// and raise at their observed rates whatever they hold.
	CardAware bool
	// Clock, if set, replaces the bot's clock: for tests.
	Clock func() time.Duration
}

// Bot is Archerfish.
type Bot struct {
	cfg   Config
	s     searcher
	bank  *bank
	clock func() time.Duration
	// posts is the blinds' posts in hand postsHand, as the bot saw them
	// before the flop: a blind posted all-in is otherwise hard to tell.
	posts     [2]int
	postsHand int
}

// New returns the bot.
func New(cfg Config) *Bot {
	b := &Bot{cfg: cfg, s: searcher{model: newModel()}, bank: newBank(cfg.Fuel), clock: cfg.Clock}
	if cfg.CardAware {
		b.s.hands = newHands(rand.New(rand.NewPCG(1, 2)))
	}
	if b.clock == nil {
		t0 := time.Now()
		b.clock = func() time.Duration { return time.Since(t0) }
	}
	return b
}

// Act decides by search; it only ever returns a move State.Legal allows.
func (b *Bot) Act(s sdk.State) sdk.Action {
	start := b.clock()
	b.s.model.read(s)
	b.s.rng = rand.New(rand.NewPCG(s.Rand.Uint64(), s.Rand.Uint64()))
	if s.Round == sdk.Preflop {
		b.posts, b.postsHand = blindPosts(s), s.Hand
	}
	var posts *[2]int
	if b.postsHand == s.Hand {
		posts = &b.posts
	}
	g, unseen := rootGame(s, posts)
	if b.s.hands != nil {
		b.s.model.past(s, &b.s.past)
	}
	more := func(iter int) bool { return iter < b.cfg.Iterations }
	if b.cfg.Iterations <= 0 {
		budget := time.Duration(b.bank.allow(b.bank.want(float64(g.pot()) / float64(s.BigBlind))))
		more = func(iter int) bool { return iter&7 != 0 || b.clock()-start < budget }
		defer func() { b.bank.spent(int64(b.clock() - start)) }()
	}
	m, _ := b.s.search(&g, s.Seat, unseen, more)
	return action(s, m)
}

// action is the league move for the search's move m at s: a fold only
// where one is allowed, any raise moved into the legal range.
func action(s sdk.State, m move) sdk.Action {
	switch {
	case m.kind == sdk.Fold && s.Legal.Fold:
		return sdk.Action{Kind: sdk.Fold}
	case m.kind == sdk.Raise && s.Legal.CanRaise():
		return s.RaiseTo(m.to)
	}
	return s.CheckOrCall()
}

// rootGame is the hand as s shows it, with the cards the seat cannot see
// (the other seats' and the board still to come) left to deal: unseen.
// posts, if not nil, is the blinds' posts as the bot saw them before the
// flop (blindPosts).
func rootGame(s sdk.State, posts *[2]int) (game, []sdk.Card) {
	g := game{n: len(s.Seats), bb: s.BigBlind, button: s.Button, round: int(s.Round), actor: s.Seat,
		dealt: len(s.Board)}
	copy(g.board[:], s.Board)
	g.hole[s.Seat] = s.Hole
	for i, x := range s.Seats {
		g.stack[i], g.in[i], g.folded[i] = x.Stack, x.InRound, x.Folded
	}
	g.put = blindsAndPast(s, posts)
	for i := 0; i < g.n; i++ {
		g.put[i] += g.in[i]
	}
	// This round's betting, replayed as the engine keeps it: the bet to
	// call, the size a full raise adds, and the bet each seat last acted
	// at (a full raise opens the betting to everyone again; a short
	// all-in does not).
	g.bet, g.minRaise = 0, g.bb
	if s.Round == sdk.Preflop {
		g.bet = g.bb
	}
	for i := range g.faced {
		g.faced[i] = -1
	}
	for _, e := range s.History {
		if e.Round != s.Round {
			continue
		}
		if e.Kind == sdk.Raise {
			if add := e.To - g.bet; add >= g.minRaise {
				g.minRaise = add
				for i := range g.faced {
					g.faced[i] = -1
				}
			}
			g.bet = e.To
			g.raises++
		}
		g.faced[e.Seat] = g.bet
	}
	var used uint64
	for _, c := range s.Hole {
		used |= 1 << c
	}
	for _, c := range s.Board {
		used |= 1 << c
	}
	unseen := make([]sdk.Card, 0, 52)
	for c := sdk.Card(0); c < 52; c++ {
		if used&(1<<c) == 0 {
			unseen = append(unseen, c)
		}
	}
	return g, unseen
}

// blindsAndPast is each seat's chips put in before this round, plus, before
// the flop, its blind. A seat's total in an earlier round is the most its
// moves there reached (a fold reads 0, so the most, not the last); a blind
// is in that total once the seat has moved. A blind that never moved before
// the flop posted all it had, or had nothing left to decide. Its post is
// posts' (what the bot saw before the flop: blindPosts), if it saw it;
// otherwise it is what the pot holds beyond every other seat's share, and
// should both blinds be unseen, the small blind is taken to have posted its
// whole blind if it could (the state alone cannot tell their posts apart).
func blindsAndPast(s sdk.State, posts *[2]int) (put [MaxSeats]int) {
	n := len(s.Seats)
	if s.Round == sdk.Preflop {
		// Before the flop the round's totals are InRound, blinds included.
		return put
	}
	var most [4][MaxSeats]int
	var moved [MaxSeats]bool
	for _, e := range s.History {
		most[e.Round][e.Seat] = max(most[e.Round][e.Seat], e.To)
		if e.Round == sdk.Preflop {
			moved[e.Seat] = true
		}
	}
	sb, bb := blindSeats(n, s.Button)
	blind := [2]int{s.BigBlind / 2, s.BigBlind}
	var silent []int
	for k, i := range [2]int{sb, bb} {
		switch {
		case moved[i]:
			most[0][i] = max(most[0][i], blind[k])
		case posts != nil:
			most[0][i] = posts[k]
		default:
			silent = append(silent, k)
		}
	}
	sum := 0
	for i := 0; i < n; i++ {
		for r := 0; r < int(s.Round); r++ {
			put[i] += most[r][i]
		}
		sum += put[i] + s.Seats[i].InRound
	}
	rest := s.Pot - sum
	seat := [2]int{sb, bb}
	switch len(silent) {
	case 1:
		put[seat[silent[0]]] += rest
	case 2:
		p := min(blind[0], rest)
		put[sb] += p
		put[bb] += rest - p
	}
	return put
}

// blindPosts is what the small and big blinds posted, read from a state
// before the flop: a blind's InRound until it moves, its whole blind after
// (a blind that can move posted all of it).
func blindPosts(s sdk.State) (posts [2]int) {
	sb, bb := blindSeats(len(s.Seats), s.Button)
	posts = [2]int{s.Seats[sb].InRound, s.Seats[bb].InRound}
	for _, e := range s.History {
		switch e.Seat {
		case sb:
			posts[0] = s.BigBlind / 2
		case bb:
			posts[1] = s.BigBlind
		}
	}
	return posts
}

// blindSeats are the chairs that post the blinds: the two after the
// button, or heads-up the button and the other.
func blindSeats(n, button int) (sb, bb int) {
	sb = (button + 1) % n
	if n == 2 {
		sb = button
	}
	return sb, (sb + 1) % n
}

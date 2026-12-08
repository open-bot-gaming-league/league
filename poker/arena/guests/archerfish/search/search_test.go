package search

import (
	"math/rand/v2"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// deal starts a random ring hand: 2 to 9 seats, stacks from a few big
// blinds to 400, the button anywhere.
func deal(t *testing.T, r *rand.Rand) *engine.RingHand {
	t.Helper()
	n := 2 + r.IntN(8)
	if r.IntN(2) == 0 {
		n = 6
	}
	stacks := make([]int, n)
	for i := range stacks {
		switch r.IntN(6) {
		case 0:
			stacks[i] = 1 + r.IntN(40_000)
		case 1:
			stacks[i] = 1 + r.IntN(400) // short: blinds posted all-in, short all-ins
		default:
			stacks[i] = 20_000
		}
	}
	perm := r.Perm(52)
	cards := make([]engine.Card, engine.RingCards(n))
	for i := range cards {
		cards[i] = engine.Card(perm[i])
	}
	h, err := engine.NewRingHand(stacks, r.IntN(n), 50, 100, cards)
	if err != nil {
		t.Fatal(err)
	}
	return h
}

// The search's model of a hand follows the engine: from any decision of a
// hand, the game rootGame builds has the engine's pot and actor, and after
// the same move it has the engine's round and next actor; at the end it
// pays each seat what the engine does, to within a split pot's odd chips.
func TestGameFollowsTheEngine(t *testing.T) {
	r := rand.New(rand.NewPCG(1, 2))
	for hand := 1; hand <= 3000; hand++ {
		h := deal(t, r)
		var g game
		var posts *[2]int // as a bot at the table sees them before the flop
		for !h.Over() {
			seat := h.ToAct()
			s := sdk.RingState(h, hand, seat, 100, r)
			if s.Round == sdk.Preflop {
				p := blindPosts(s)
				posts = &p
			}
			g, _ = rootGame(s, posts)
			if g.pot() != s.Pot || g.actor != seat {
				t.Fatalf("hand %d: pot %d actor %d, the engine's %d and %d", hand, g.pot(), g.actor, s.Pot, seat)
			}
			for i := range s.Seats {
				if g.put[i] != h.Seats[i].Put {
					t.Fatalf("hand %d: seat %d put %d, the engine's %d (log %v)", hand, i, g.put[i], h.Seats[i].Put, h.Log)
				}
			}
			sameLegal(t, hand, "at the root", &g, s.Legal)
			var ms [maxKids]move
			for _, m := range ms[:moves(&g, seat, &ms)] {
				if a := action(s, m); a.Kind != m.kind && !(m.kind == sdk.Call && a.Kind == sdk.Check) || a.Kind == sdk.Raise && a.To != m.to {
					t.Fatalf("hand %d: the search's move %+v is not legal here (%+v)", hand, m, s.Legal)
				}
			}
			a := sdk.Random{}.Act(s)
			m := move{kind: a.Kind, to: a.To}
			if a.Kind == sdk.Check {
				m.kind = sdk.Call
			}
			if err := sdk.PlayRing(h, a); err != nil {
				t.Fatal(err)
			}
			for i := range h.Seats {
				g.hole[i] = h.Seats[i].Hole
			}
			g.play(seat, m)
			if h.Over() != g.over() || !h.Over() && (h.Round() != g.round || h.ToAct() != g.actor) {
				t.Fatalf("hand %d after seat %d's %v: over %v round %d actor %d, the engine's %v %d %d",
					hand, seat, a, g.over(), g.round, g.actor, h.Over(), h.Round(), h.ToAct())
			}
			if !h.Over() { // the game played forward, not rebuilt: what the tree's later seats may do
				sameLegal(t, hand, "played forward", &g, sdk.RingState(h, hand, h.ToAct(), 100, r).Legal)
			}
		}
		if g.n == 0 {
			continue // no one had a decision: the blinds put every seat that could act all-in
		}
		copy(g.board[:], h.Board()) // the whole board: the hand is over
		for i := range h.Seats {
			// Odd chips of a split pot the search leaves out.
			if got := g.won(i); abs(got-h.Won()[i]) >= len(h.Seats) {
				t.Fatalf("hand %d: seat %d won %d, the engine says %d\nputs %v %v\nfolded %v\nlog %v", hand, i, got, h.Won()[i], g.put, func() (p []int) {
					for _, x := range h.Seats {
						p = append(p, x.Put)
					}
					return
				}(), g.folded, h.Log)
			}
		}
	}
}

// Every move the bot makes is one the engine allows, at tables of 2 to 9
// seats, with the other seats playing at random.
func TestLegalOverRandomHands(t *testing.T) {
	r := rand.New(rand.NewPCG(3, 4))
	b, aware := New(Config{Iterations: 200}), New(Config{Iterations: 200, CardAware: true})
	hands := 400
	if testing.Short() {
		hands = 50
	}
	for hand := 1; hand <= hands; hand++ {
		h := deal(t, r)
		me := r.IntN(len(h.Seats))
		for !h.Over() {
			seat := h.ToAct()
			s := sdk.RingState(h, hand, seat, 100, r)
			var a sdk.Action
			if seat == me {
				a = b.Act(s)
				if hand%2 == 0 {
					a = aware.Act(s)
				}
				if !s.Legal.Allows(a) {
					t.Fatalf("hand %d: %v is not allowed by %+v", hand, a, s.Legal)
				}
			} else {
				a = sdk.Random{}.Act(s)
			}
			if err := sdk.PlayRing(h, a); err != nil {
				t.Fatal(err)
			}
		}
	}
}

func abs(x int) int { return max(x, -x) }

// sameLegal fails unless the seat to act in g may raise exactly when, and
// to exactly the amounts, the engine allows, and must call what it says.
func sameLegal(t *testing.T, hand int, where string, g *game, l sdk.Legal) {
	t.Helper()
	i := g.actor
	if g.canRaise(i) != l.CanRaise() || g.facing(i) != l.Fold || g.facing(i) && g.toCall(i) != l.Call {
		t.Fatalf("hand %d, %s: seat %d raise %v facing %v call %d; the engine's %+v", hand, where, i, g.canRaise(i), g.facing(i), g.toCall(i), l)
	}
	if l.CanRaise() && (g.clampRaise(i, 0) != l.MinTo || g.clampRaise(i, 1<<30) != l.MaxTo) {
		t.Fatalf("hand %d, %s: seat %d raises %d-%d; the engine's %d-%d", hand, where, i, g.clampRaise(i, 0), g.clampRaise(i, 1<<30), l.MinTo, l.MaxTo)
	}
}

// fixed plays moves from a hand at a table with the button in chair 0 and
// blinds 50/100.
func fixed(t *testing.T, stacks []int, moves ...sdk.Action) (*engine.RingHand, sdk.State) {
	t.Helper()
	cards := make([]engine.Card, engine.RingCards(len(stacks)))
	for i := range cards {
		cards[i] = engine.Card(i)
	}
	h, err := engine.NewRingHand(stacks, 0, 50, 100, cards)
	if err != nil {
		t.Fatal(err)
	}
	for _, a := range moves {
		if err := sdk.PlayRing(h, a); err != nil {
			t.Fatal(err)
		}
	}
	return h, sdk.RingState(h, 1, h.ToAct(), 100, rand.New(rand.NewPCG(1, 1)))
}

var (
	call = sdk.Action{Kind: sdk.Call}
	fold = sdk.Action{Kind: sdk.Fold}
)

func raiseTo(to int) sdk.Action { return sdk.Action{Kind: sdk.Raise, To: to} }

// A small blind posted all-in for less, and a big blind that later calls
// all-in: each is credited its own chips, so the side pots are the
// engine's (the shortfall is not the big blind's).
func TestShortBlindsKeepTheirOwnChips(t *testing.T) {
	h, s := fixed(t, []int{20000, 30, 250, 20000}, raiseTo(250), call, call)
	g, _ := rootGame(s, nil)
	if s.Round != sdk.Flop {
		t.Fatalf("fixture: round %v", s.Round)
	}
	for i := range h.Seats {
		if g.put[i] != h.Seats[i].Put {
			t.Errorf("seat %d put %d, the engine's %d", i, g.put[i], h.Seats[i].Put)
		}
	}
}

// A short all-in does not reopen the betting to a seat that has acted;
// short all-ins that add up to a full raise do.
func TestShortAllInsReopenOnlyAsAFullRaise(t *testing.T) {
	for _, c := range []struct {
		name   string
		stacks []int
		moves  []sdk.Action
		raise  bool
	}{
		{"one short all-in", []int{20000, 20000, 20000, 20000, 300, 20000},
			[]sdk.Action{raiseTo(250), raiseTo(300), call, fold, fold, fold}, false},
		{"two that make a full raise", []int{20000, 20000, 20000, 20000, 300, 400},
			[]sdk.Action{raiseTo(250), raiseTo(300), raiseTo(400), fold, fold, call}, true},
	} {
		_, s := fixed(t, c.stacks, c.moves...)
		if s.Seat != 3 || s.Legal.CanRaise() != c.raise {
			t.Fatalf("%s: fixture: seat %d, %+v", c.name, s.Seat, s.Legal)
		}
		g, _ := rootGame(s, nil)
		if g.canRaise(s.Seat) != c.raise {
			t.Errorf("%s: the search lets seat %d raise: %v; the engine: %v", c.name, s.Seat, g.canRaise(s.Seat), c.raise)
		}
		var ms [maxKids]move
		for _, m := range ms[:moves(&g, s.Seat, &ms)] {
			if m.kind == sdk.Raise && !c.raise {
				t.Errorf("%s: the search prices a raise to %d", c.name, m.to)
			}
		}
	}
}

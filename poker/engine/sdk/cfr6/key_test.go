package cfr6

import (
	"math/rand/v2"
	"strings"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

func TestHand169(t *testing.T) {
	count := map[int]int{}
	for a := 0; a < 52; a++ {
		for b := a + 1; b < 52; b++ {
			count[Hand169([2]sdk.Card{sdk.Card(a), sdk.Card(b)})]++
		}
	}
	if len(count) != 169 {
		t.Fatalf("%d classes, want 169", len(count))
	}
	for c, n := range count {
		want := map[bool]int{true: 6}[c < 13]
		if c >= 13 && c < 13+78 {
			want = 4
		} else if c >= 13+78 {
			want = 12
		}
		if c < 0 || c >= 169 || n != want {
			t.Fatalf("class %d has %d hands, want %d", c, n, want)
		}
	}
}

func TestPairIndex(t *testing.T) {
	for i, p := range pairs {
		if got := pairIndex(p[0], p[1]); got != i {
			t.Fatalf("pairIndex%v = %d, want %d", p, got, i)
		}
		if got := pairIndex(p[1], p[0]); got != i {
			t.Fatalf("pairIndex reversed %v = %d, want %d", p, got, i)
		}
	}
}

func cards(t *testing.T, names ...string) []sdk.Card {
	var cs []sdk.Card
	for _, n := range names {
		c, err := sdk.ParseCard(n)
		if err != nil {
			t.Fatal(err)
		}
		cs = append(cs, c)
	}
	return cs
}

// HS against a brute force count over the opponent pairs.
func TestHS(t *testing.T) {
	r := rand.New(rand.NewPCG(1, 2))
	for trial := 0; trial < 30; trial++ {
		deck := r.Perm(52)
		hole := [2]sdk.Card{sdk.Card(deck[0]), sdk.Card(deck[1])}
		board := make([]sdk.Card, 3+trial%3)
		for i := range board {
			board[i] = sdk.Card(deck[2+i])
		}
		me := sdk.Strength(hole[:], board)
		used := map[sdk.Card]bool{hole[0]: true, hole[1]: true}
		for _, c := range board {
			used[c] = true
		}
		win2, n := 0, 0
		for a := 0; a < 52; a++ {
			for b := a + 1; b < 52; b++ {
				if used[sdk.Card(a)] || used[sdk.Card(b)] {
					continue
				}
				n++
				s := sdk.Strength([]sdk.Card{sdk.Card(a), sdk.Card(b)}, board)
				if me > s {
					win2 += 2
				} else if me == s {
					win2++
				}
			}
		}
		if got, want := HS(hole, board), float64(win2)/float64(2*n); got != want {
			t.Fatalf("HS(%v, %v) = %v, want %v", hole, board, got, want)
		}
	}
	if v := HS([2]sdk.Card(cards(t, "As", "Ah")), cards(t, "2c", "7d", "Js")); v < .9 {
		t.Errorf("AA on 2-7-J: HS %v, want > .9", v)
	}
}

func TestDraws(t *testing.T) {
	for _, c := range []struct {
		hole, board []string
		want        int
	}{
		{[]string{"9h", "8h"}, []string{"7c", "6d", "2s"}, 1},       // open-ender
		{[]string{"Ah", "2h"}, []string{"Kh", "7h", "9c"}, 2},       // nut flush draw
		{[]string{"9h", "8h"}, []string{"7h", "6h", "2s"}, 3},       // both
		{[]string{"Ac", "Kd"}, []string{"7h", "6h", "2s"}, 0},       // nothing
		{[]string{"9h", "8c"}, []string{"7d", "6d", "5s"}, 0},       // made straight
		{[]string{"Ac", "Kd"}, []string{"9h", "8h", "7d", "6s"}, 0}, // board's draw
	} {
		h := cards(t, c.hole...)
		if got := drawClass([2]sdk.Card{h[0], h[1]}, cards(t, c.board...)); got != c.want {
			t.Errorf("drawClass(%v on %v) = %d, want %d", c.hole, c.board, got, c.want)
		}
	}
}

// walkTree visits every abstract decision reachable from h, playing each
// allowed abstract action, and records the distinct (round, seq) keys
// where round == only.
func walkTree(t *testing.T, h *engine.RingHand, only sdk.Round, seen map[string]bool) {
	walk(t, h, only, seen, false)
}

// walk is walkTree; with limps, it also takes the limps the trainer deals
// as chance events.
func walk(t *testing.T, h *engine.RingHand, only sdk.Round, seen map[string]bool, limps bool) {
	if h.Over() || sdk.Round(h.Round()) > only {
		return
	}
	s := sdk.RingState(h, 1, h.ToAct(), 100, nil)
	in := Abstract(&s, func([2]sdk.Card, []sdk.Card) float64 { return .5 })
	if in.OffTree {
		t.Fatalf("abstract play went off the tree: %s", in.Seq)
	}
	if in.Round == only {
		seen[string(in.Seq)] = true
	}
	for a, ok := range in.Allowed(&s) {
		if !ok {
			continue
		}
		h2 := h.Clone()
		m := Move(&s, &in, a)
		if !s.Legal.Allows(m) {
			t.Fatalf("Move %d = %v not legal at %s", a, m, in.Seq)
		}
		if err := sdk.PlayRing(h2, m); err != nil {
			t.Fatal(err)
		}
		walk(t, h2, only, seen, limps)
	}
	if limps && in.LimpSpot(&s) {
		h2 := h.Clone()
		if err := sdk.PlayRing(h2, sdk.Action{Kind: sdk.Call}); err != nil {
			t.Fatal(err)
		}
		walk(t, h2, only, seen, limps)
	}
}

func deal(t *testing.T, stacks []int, button int) *engine.RingHand {
	cs := make([]engine.Card, engine.RingCards(len(stacks)))
	for i := range cs {
		cs[i] = engine.Card(i)
	}
	h, err := engine.NewRingHand(stacks, button, 50, 100, cs)
	if err != nil {
		t.Fatal(err)
	}
	return h
}

// The preflop tree the code plays has 33,969 decision histories at six
// seats, deep stacks.
func TestPreflopTreeSize(t *testing.T) {
	seen := map[string]bool{}
	walkTree(t, deal(t, []int{40000, 40000, 40000, 40000, 40000, 40000}, 0), sdk.Preflop, seen)
	if len(seen) != 33969 {
		t.Fatalf("%d preflop histories, want 33,969", len(seen))
	}
}

// With the limps the trainer deals, the preflop tree has 250,270
// decision histories.
func TestPreflopTreeSizeWithLimps(t *testing.T) {
	seen := map[string]bool{}
	walk(t, deal(t, []int{40000, 40000, 40000, 40000, 40000, 40000}, 0), sdk.Preflop, seen, true)
	if len(seen) != 250270 {
		t.Fatalf("%d preflop histories with limps, want 250,270", len(seen))
	}
}

// Six seats see a flop (an open, five calls); the flop tree is 2,538
// histories (multiway cap 2), and heads-up it is 8 (cap 3).
func TestFlopTreeSize(t *testing.T) {
	for _, c := range []struct {
		calls int
		want  int
	}{{5, 2538}, {1, 8}} {
		h := deal(t, []int{40000, 40000, 40000, 40000, 40000, 40000}, 0)
		// UTG (seat 3) opens; then c.calls seats call and the rest fold.
		play := func(a int) {
			s := sdk.RingState(h, 1, h.ToAct(), 100, nil)
			in := Abstract(&s, nil)
			if err := sdk.PlayRing(h, Move(&s, &in, a)); err != nil {
				t.Fatal(err)
			}
		}
		play(R)
		for i := 0; i < 5; i++ {
			if i < c.calls {
				play(C)
			} else {
				play(F)
			}
		}
		seen := map[string]bool{}
		walkTree(t, h, sdk.Flop, seen)
		if len(seen) != c.want {
			t.Errorf("%d seats on the flop: %d histories, want %d", c.calls+1, len(seen), c.want)
		}
	}
}

// A limp and a raise past the cap map back onto the tree.
func TestOffTreeMapping(t *testing.T) {
	h := deal(t, []int{40000, 40000, 40000, 40000, 40000, 40000}, 0)
	if err := h.Play(engine.ActCall, 100); err != nil { // UTG limps
		t.Fatal(err)
	}
	s := sdk.RingState(h, 1, h.ToAct(), 100, nil)
	in := Abstract(&s, nil)
	if string(in.Seq) != "C" || in.OffTree || in.Raises != 0 || in.Limpers != 1 {
		t.Fatalf("after a limp: seq %q offTree %v raises %d limpers %d", in.Seq, in.OffTree, in.Raises, in.Limpers)
	}
	if in.Allowed(&s)[C] || !in.LimpSpot(&s) {
		t.Fatal("the strategy may limp behind a limper")
	}
	// Over one limper the raise is to 4 big blinds.
	if m := Move(&s, &in, R); m != (sdk.Action{Kind: sdk.Raise, To: 400}) {
		t.Fatalf("raise over one limper: %v", m)
	}
	// Five min-raises: the fifth is past the cap and keys as a call.
	to := 200
	for i := 0; i < 5; i++ {
		if err := h.Play(engine.ActBet, to); err != nil {
			t.Fatal(err)
		}
		to += 100
	}
	s = sdk.RingState(h, 1, h.ToAct(), 100, nil)
	in = Abstract(&s, nil)
	if in.Raises != PreflopCap || in.Allowed(&s)[R] {
		t.Fatalf("past the cap: raises %d, raise allowed %v (seq %q)", in.Raises, in.Allowed(&s)[R], in.Seq)
	}
}

// The fallback never limps: behind a limper, a hand that would call the
// price folds, and a strong one raises.
func TestFallbackNeverLimps(t *testing.T) {
	h := deal(t, []int{40000, 40000, 40000, 40000, 40000, 40000}, 0)
	if err := h.Play(engine.ActCall, 100); err != nil { // UTG limps
		t.Fatal(err)
	}
	s := sdk.RingState(h, 1, h.ToAct(), 100, nil)
	in := Abstract(&s, nil)
	for _, c := range []struct {
		hole string
		want int
	}{{"9h8c", F}, {"7d2c", F}, {"AhKc", R}} {
		hc := cards(t, c.hole[:2], c.hole[2:])
		s.Hole = [2]sdk.Card{hc[0], hc[1]}
		if got := Fallback(&s, &in); got != c.want {
			t.Errorf("%s behind a limper: fallback %d, want %d", c.hole, got, c.want)
		}
	}
}

// The hands Fallback raises before the flop (preflopStrength >= .85).
func TestPreflopStrengthRaises(t *testing.T) {
	const ranks = "23456789TJQKA"
	var got []string
	for i := len(ranks) - 1; i >= 0; i-- {
		for j := i; j >= 0; j-- {
			for _, suited := range []bool{true, false} {
				if i == j && suited {
					continue
				}
				s2 := "c"
				if suited {
					s2 = "h"
				}
				hc := cards(t, ranks[i:i+1]+"h", ranks[j:j+1]+s2)
				if preflopStrength([2]sdk.Card{hc[0], hc[1]}) >= .85 {
					name := ranks[i:i+1] + ranks[j:j+1]
					if i != j {
						name += map[bool]string{true: "s", false: "o"}[suited]
					}
					got = append(got, name)
				}
			}
		}
	}
	want := "AA AKs AKo AQs AQo AJs KK KQs QQ JJ TT"
	if g := strings.Join(got, " "); g != want {
		t.Fatalf("raises %s, want %s", g, want)
	}
}

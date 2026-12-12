package session

import (
	"fmt"
	"math/rand/v2"
	"slices"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
)

// The streams' rule is fixed: a stored seed must deal the same cards and
// seat the same bots in every later build. A change to seeds.go fails here.
func TestStreamsAreFixed(t *testing.T) {
	if got := [2]uint64{TableSeed(1, 0), TableSeed(1, 1)}; got != [2]uint64{9171589269695500165, 10990309998133039731} {
		t.Errorf("TableSeed(1, 0..1) = %v", got)
	}
	if got := fmt.Sprint(Deck(5, 17, 6)[:4]); got != "[Qc 7c 4h Qs]" {
		t.Errorf("Deck(5, 17, 6) starts %s", got)
	}
	if got := Draw(9, 3, 5); got != 1 {
		t.Errorf("Draw(9, 3, 5) = %d", got)
	}
}

// The cards are ChaCha8's, keyed with the deck stream's whole digest, not
// the PCG every other stream uses.
func TestTheDeckIsChaCha8(t *testing.T) {
	for _, c := range [][2]uint64{{5, 17}, {0, 1}, {1 << 63, 99999}} {
		p := rand.New(rand.NewChaCha8(digest(c[0], "deck", c[1]))).Perm(52)
		d := Deck(c[0], int(c[1]), 6)
		for i := range d {
			if int(d[i]) != p[i] {
				t.Fatalf("Deck(%d, %d) card %d: %v, ChaCha8 deals %v", c[0], c[1], i, d[i], engine.Card(p[i]))
			}
		}
		if q := stream(c[0], "deck", c[1]).Perm(52); slices.Equal(q[:len(d)], p[:len(d)]) {
			t.Fatalf("Deck(%d, %d): PCG deals the same cards", c[0], c[1])
		}
	}
}

// BenchmarkDeck is one hand's cards: the deck stream made and shuffled.
func BenchmarkDeck(b *testing.B) {
	for i := 0; b.Loop(); i++ {
		Deck(7, i, 6)
	}
}

// Neighbouring names look unrelated: decks of neighbouring seeds, hands and
// tables agree card for card only as often as two unrelated decks do (17
// of 52 positions dealt at six seats: on average 17/52 ≈ 0.33 matches a
// pair). A floor, not proof of independence (PCG(seed, k) alone passes it
// too): it fails if a name's seed, number or table stops reaching its
// stream.
func TestNeighbouringStreamsLookUnrelated(t *testing.T) {
	const pairs = 4000
	n := len(Deck(0, 1, 6))
	for _, c := range []struct {
		name string
		deck func(i int) ([]string, []string)
	}{
		{"seeds", func(i int) ([]string, []string) { return cards(Deck(uint64(i), 1, 6)), cards(Deck(uint64(i)+1, 1, 6)) }},
		{"hands", func(i int) ([]string, []string) { return cards(Deck(7, i+1, 6)), cards(Deck(7, i+2, 6)) }},
		{"tables", func(i int) ([]string, []string) {
			return cards(Deck(TableSeed(3, i), 1, 6)), cards(Deck(TableSeed(3, i+1), 1, 6))
		}},
	} {
		same := 0
		for i := 0; i < pairs; i++ {
			a, b := c.deck(i)
			for j := range a {
				if a[j] == b[j] {
					same++
				}
			}
		}
		mean, want := float64(same)/pairs, float64(n)/52
		if mean < want-0.05 || mean > want+0.05 { // the mean's SE is about 0.009
			t.Errorf("%s: %.3f matching cards a pair, want %.3f", c.name, mean, want)
		}
	}
}

// Each label and number names its own stream, and the label's length is
// part of the name, so no two names run together.
func TestStreamNamesAreDistinct(t *testing.T) {
	first := map[uint64]string{}
	for _, label := range []string{"table", "button", "deck", "entry", "replace", "", "d", "de"} {
		for k := uint64(0); k < 50; k++ {
			v := stream(11, label, k).Uint64()
			name := fmt.Sprintf("%q/%d", label, k)
			if other, ok := first[v]; ok {
				t.Fatalf("%s and %s start alike", name, other)
			}
			first[v] = name
		}
	}
	if digest(1, "ab", 0) == digest(1, "a", 0) {
		t.Fatal("labels run together")
	}
	seeds := map[uint64]int{}
	for i := 0; i < 100000; i++ {
		s := TableSeed(2, i)
		if j, ok := seeds[s]; ok {
			t.Fatalf("tables %d and %d share a seed", j, i)
		}
		seeds[s] = i
	}
}

func cards[C fmt.Stringer](cs []C) []string {
	out := make([]string, len(cs))
	for i, c := range cs {
		out[i] = c.String()
	}
	return out
}

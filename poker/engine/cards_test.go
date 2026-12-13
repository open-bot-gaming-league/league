package engine

import "testing"

// ParseCard reads back every card's name; Rank and Suit take it apart.
func TestParseCard(t *testing.T) {
	for c := Card(0); c < maxDeck; c++ {
		got, err := ParseCard(c.String())
		if err != nil || got != c {
			t.Fatalf("ParseCard(%q) = %v, %v", c.String(), got, err)
		}
		if name := c.String(); cardRanks[c.Rank()] != name[0] || cardSuits[c.Suit()] != name[1] {
			t.Fatalf("%s: rank %d, suit %d", name, c.Rank(), c.Suit())
		}
	}
	for _, bad := range []string{"", "A", "1s", "Ax", "AsK", "as"} {
		if _, err := ParseCard(bad); err == nil {
			t.Errorf("ParseCard(%q): no error", bad)
		}
	}
}

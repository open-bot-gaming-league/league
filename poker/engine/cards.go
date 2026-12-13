package engine

import (
	"fmt"
	"strings"
)

// Card is one card of the 52: rank*4 + suit, rank 0 the deuce to 12 the
// ace, suit 0 to 3 clubs, diamonds, hearts, spades.
type Card uint8

const (
	maxDeck  = 52
	numSuits = 4
)

const cardRanks, cardSuits = "23456789TJQKA", "cdhs"

// String is the usual two-character name, rank then suit: "As", "Td".
func (c Card) String() string {
	if c >= maxDeck {
		return "??"
	}
	return string([]byte{cardRanks[c>>2], cardSuits[c&3]})
}

// ParseCard reads a card's two-character name, as String writes it.
func ParseCard(s string) (Card, error) {
	if len(s) == 2 {
		r, u := strings.IndexByte(cardRanks, s[0]), strings.IndexByte(cardSuits, s[1])
		if r >= 0 && u >= 0 {
			return Card(r<<2 | u), nil
		}
	}
	return 0, fmt.Errorf("engine: %q is not a card (rank 23456789TJQKA, then suit cdhs)", s)
}

// Rank is the card's rank, 0 (the deuce) to 12 (the ace).
func (c Card) Rank() int { return int(c >> 2) }

// Suit is the card's suit, 0 to 3: clubs, diamonds, hearts, spades.
func (c Card) Suit() int { return int(c & 3) }

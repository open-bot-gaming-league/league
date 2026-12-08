package main

import "testing"

// Every 36 consecutive hands put hero at each of the six positions six times.
func TestChairsCoverPositions(t *testing.T) {
	for start := 1; start <= 36; start++ {
		var pos [6]int
		for hand := start; hand < start+36; hand++ {
			hero, button := chairs(hand)
			pos[(hero-button+6)%6]++
		}
		if pos != [6]int{6, 6, 6, 6, 6, 6} {
			t.Fatalf("from hand %d: positions %v", start, pos)
		}
	}
}

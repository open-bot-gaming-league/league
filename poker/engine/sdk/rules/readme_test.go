package rules

import (
	"os"
	"strings"
	"testing"
)

// readmeBook is the rule file behind the README's trace example.
const readmeBook = `rules:
  - name: value top pair+
    when: {street: flop, hand: [top_pair, strong]}
    play: [raise 2/3 pot 70%, call]
  - name: semibluff draws
    when: {street: flop, hand: draw, action: bet}
    play: [raise 3x 60%, call]
  - name: raise small cbets more
    kind: modifier
    when: {street: flop, action: cbet, bet: small}
    adjust: {raise: x1.5}
`

// readmeTrace is the README's trace example as the bot prints it: the
// CO opens, the BTN calls, the blinds fold; on the flop the CO bets 200
// and the BTN, holding AhTh on Td7h2h, decides.
func readmeTrace(t *testing.T) string {
	t.Helper()
	sp := spotAfter(t, "f f r250 c f f r200")
	s := sp.State
	s.Hole = holeCards(t, "Ah Th")
	s.Board = parseCards(t, "Td 7h 2h")
	return book(t, readmeBook).Decide(NewSpot(s, sp.Book, sp.Stats)).String()
}

// The README's trace example is what the bot prints for that spot.
func TestREADMETrace(t *testing.T) {
	got := readmeTrace(t)
	readme, err := os.ReadFile("README.md")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(readme), "```\n"+got+"\n```") {
		t.Errorf("the README's trace example is not what the bot prints; it prints:\n%s", got)
	}
}

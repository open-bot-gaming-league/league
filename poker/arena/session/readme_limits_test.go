package session

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// The SDK's README states a ring seat's limits as Limits gives them, so a
// coach sizing a bot reads the numbers the league plays under.
func TestTheSDKReadmeStatesTheSeatLimits(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("..", "..", "engine", "sdk", "README.md"))
	if err != nil {
		t.Fatal(err)
	}
	_, box, found := strings.Cut(string(b), "> **Lightweight limits**\n")
	if !found {
		t.Fatal("the SDK README has no Lightweight limits box")
	}
	box, _, _ = strings.Cut(box, "\n\n")
	text := strings.Join(strings.Fields(strings.ReplaceAll(box, "\n> ", " ")), " ")
	l := Limits().Filled()
	for _, d := range []time.Duration{l.DecisionTimeout, l.StartTimeout} {
		if d%time.Second != 0 {
			t.Fatalf("%v is not a whole number of seconds: say it another way here", d)
		}
	}
	for _, n := range []uint64{l.FuelPerDecision, l.DecisionFuel, l.StartFuel} {
		if n%1_000_000 != 0 {
			t.Fatalf("%d is not a whole number of millions: say it another way here", n)
		}
	}
	words := func(n uint64) string {
		if n%1_000_000_000 == 0 {
			return fmt.Sprintf("%d billion", n/1_000_000_000)
		}
		return fmt.Sprintf("%d million", n/1_000_000)
	}
	commas := func(n uint64) string {
		s := fmt.Sprint(n)
		for i := len(s) - 3; i > 0; i -= 3 {
			s = s[:i] + "," + s[i:]
		}
		return s
	}
	for _, want := range []string{
		fmt.Sprintf("%d GiB for its memory and its data files together", l.MemoryBytes>>30),
		fmt.Sprintf("%s fuel added to the bank each decision", words(l.FuelPerDecision)),
		fmt.Sprintf("The bank starts at %s fuel", words(l.DecisionFuel)),
		fmt.Sprintf("one decision can spend at most %s fuel", words(l.DecisionFuel)),
		"Unspent fuel carries over without a cap on the bank",
		fmt.Sprintf("take at most %d seconds of wall clock time", l.DecisionTimeout/time.Second),
		fmt.Sprintf("%s fuel and %d seconds to load the bot", words(l.StartFuel), l.StartTimeout/time.Second),
		fmt.Sprintf("each WASI call costs %s fuel, plus %d fuel for each byte it is charged for", commas(l.CallFuel), l.ByteFuel),
	} {
		if !strings.Contains(text, want) {
			t.Errorf("the SDK README does not say %q", want)
		}
	}
	// The league's submit check refuses data that leaves a bot no memory by the same number.
	bots, err := os.ReadFile(filepath.Join("..", "..", "..", "mcp", "bots.py"))
	if err != nil {
		t.Fatal(err)
	}
	if want := fmt.Sprintf("\nSEAT_BYTES = %d << 30\n", l.MemoryBytes>>30); !strings.Contains(string(bots), want) {
		t.Errorf("mcp/bots.py does not say %q", want)
	}
	if l.MemoryBytes != 1<<30 || arena.DefaultLimits().DecisionFuel != l.DecisionFuel {
		t.Fatalf("limits moved: %+v", l)
	}
}

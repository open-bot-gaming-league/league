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
	text := strings.Join(strings.Fields(string(b)), " ")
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
		"2 GiB of memory",
		fmt.Sprintf("gets %s fuel for each decision, banked", words(l.FuelPerDecision)),
		fmt.Sprintf("may spend up to %s, which is also the bank at the start", words(l.DecisionFuel)),
		fmt.Sprintf("has %d seconds of wall clock", l.DecisionTimeout/time.Second),
		fmt.Sprintf("has %s fuel and %d seconds", words(l.StartFuel), l.StartTimeout/time.Second),
		fmt.Sprintf("each WASI call (a file read, a directory listing) costs %s fuel, plus %d fuel for each byte it is charged for", commas(l.CallFuel), l.ByteFuel),
	} {
		if !strings.Contains(text, want) {
			t.Errorf("the SDK README does not say %q", want)
		}
	}
	if l.MemoryBytes != 2<<30 || arena.DefaultLimits().DecisionFuel != l.DecisionFuel {
		t.Fatalf("limits moved: %+v", l)
	}
}

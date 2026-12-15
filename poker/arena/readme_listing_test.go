package arena

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The SDK README says a directory listing is charged for the buffer the
// bot passes up to one call's cap; the cap it names is maxIO.
func TestTheSDKReadmeStatesTheListingCap(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("..", "engine", "sdk", "README.md"))
	if err != nil {
		t.Fatal(err)
	}
	if maxIO%(1<<20) != 0 {
		t.Fatalf("maxIO %d is not a whole number of MiB: say it another way here", maxIO)
	}
	text := strings.Join(strings.Fields(string(b)), " ")
	want := fmt.Sprintf("a directory listing for the buffer you pass (up to %d MiB)", maxIO>>20)
	if !strings.Contains(text, want) {
		t.Errorf("the SDK README does not say %q", want)
	}
}

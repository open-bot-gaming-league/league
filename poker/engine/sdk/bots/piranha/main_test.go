package main

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"

	nn "github.com/open-bot-gaming-league/league/poker/engine/sdk/neural"
)

func TestWeightsRequired(t *testing.T) {
	path := filepath.Join(t.TempDir(), "piranha.bin")
	if bot, err := load(path); bot != nil || !errors.Is(err, fs.ErrNotExist) {
		t.Fatalf("missing weights: bot %T, err %v", bot, err)
	}
	data := make([]byte, nn.Size)
	copy(data, nn.WeightsMagic)
	if err := os.WriteFile(path, data, 0600); err != nil {
		t.Fatal(err)
	}
	if bot, err := load(path); bot != nil || err == nil || !strings.Contains(err.Error(), "weights sha256") {
		t.Fatalf("unrecognized weights: bot %T, err %v", bot, err)
	}
}

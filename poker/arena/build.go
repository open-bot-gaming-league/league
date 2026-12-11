package arena

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Build compiles the Go bot in package directory dir to a wasm bot
// module (a WASI reactor) with the local Go toolchain; flags are added to
// go build's (say, -tags=...).
func Build(dir string, flags ...string) ([]byte, error) {
	tmp, err := os.MkdirTemp("", "arena-build-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(tmp)
	out := filepath.Join(tmp, "bot.wasm")
	cmd := exec.Command("go", append(append([]string{"build", "-buildmode=c-shared", "-o", out}, flags...), ".")...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), "GOOS=wasip1", "GOARCH=wasm")
	if b, err := cmd.CombinedOutput(); err != nil {
		return nil, fmt.Errorf("arena: building %s: %v\n%s", dir, err, b)
	}
	return os.ReadFile(out)
}

// HouseData is a trained house bot's files in the house-bot cache, as the
// house guest's data: /data/buckets.bin and /data/blueprint.bp.
func HouseData(id string) (Files, error) {
	hb, ok := sdk.Houses().Bots[id]
	if !ok {
		return nil, fmt.Errorf("arena: no house bot %q", id)
	}
	dir, err := sdk.HouseCacheDir()
	if err != nil {
		return nil, err
	}
	f := Files{"buckets.bin": filepath.Join(dir, hb.Buckets), "blueprint.bp": filepath.Join(dir, hb.Blueprint)}
	for _, path := range f {
		if _, err := os.Stat(path); err != nil {
			return nil, fmt.Errorf("arena: %s is not downloaded (%v): go run ./sdk/cmd/house download %s, in poker/engine", hb.Name, err, id)
		}
	}
	return f, nil
}

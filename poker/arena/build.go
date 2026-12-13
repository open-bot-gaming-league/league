package arena

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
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

package session

import (
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// stampFlag is the -ldflags argument the image's builds stamp a revision
// in with (deploy/cloudrun/Dockerfile; mcp/test_image.py checks they do).
const stampFlag = "-X github.com/open-bot-gaming-league/league/poker/arena/session.stampedRevision="

// A binary built with the stamp names that revision, whether or not the
// toolchain also has a VCS stamp; one built without it (and without VCS)
// is "devel".
func TestRunnerVersionStamp(t *testing.T) {
	for _, c := range []struct{ name, stamp, vcs, want string }{
		{"stamp", "0123456789abcdef0123456789abcdef01234567", "-buildvcs=false", "0123456789abcdef0123456789abcdef01234567"},
		{"stamp over VCS", "0123456789abcdef0123456789abcdef01234567", "-buildvcs=true", "0123456789abcdef0123456789abcdef01234567"},
		{"neither", "", "-buildvcs=false", "devel"},
	} {
		t.Run(c.name, func(t *testing.T) {
			bin := filepath.Join(t.TempDir(), "runner")
			build := exec.Command("go", "build", c.vcs, "-ldflags", stampFlag+c.stamp, "-o", bin, "./testdata/runner")
			if out, err := build.CombinedOutput(); err != nil {
				t.Fatalf("build: %v\n%s", err, out)
			}
			if c.vcs == "-buildvcs=true" {
				// Outside a git checkout (a git archive) the toolchain stamps
				// no VCS revision, and there is nothing for the stamp to beat.
				info, err := exec.Command("go", "version", "-m", bin).Output()
				if err != nil {
					t.Fatal(err)
				}
				if !strings.Contains(string(info), "vcs.revision=") {
					t.Skip("this tree has no VCS revision to stamp (not a git checkout)")
				}
			}
			out, err := exec.Command(bin).Output()
			if got := strings.TrimSpace(string(out)); err != nil || got != c.want {
				t.Errorf("%q: %v; want %q", got, err, c.want)
			}
		})
	}
}

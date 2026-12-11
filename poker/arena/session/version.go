package session

import "runtime/debug"

// stampedRevision is the source revision a build stamps in with
// -ldflags "-X github.com/open-bot-gaming-league/league/poker/arena/session.stampedRevision=<sha>",
// as the image's builds do: they build from a copy of the tree without
// .git, so the toolchain has no VCS stamp to give.
var stampedRevision string

// devel is the version of a binary with no revision to give (go run, go test).
const devel = "devel"

// RunnerVersion is this binary's source revision, which plans and table
// records carry so anyone can rebuild what played: the one stamped in at
// build (stampedRevision), else the toolchain's VCS stamp (the commit, with
// "+dirty" when the tree had changes), else "devel" (go run, go test).
func RunnerVersion() string {
	if stampedRevision != "" {
		return stampedRevision
	}
	info, ok := debug.ReadBuildInfo()
	if !ok {
		return devel
	}
	var rev, dirty string
	for _, s := range info.Settings {
		switch s.Key {
		case "vcs.revision":
			rev = s.Value
		case "vcs.modified":
			if s.Value == "true" {
				dirty = "+dirty"
			}
		}
	}
	if rev == "" {
		return devel
	}
	return rev + dirty
}

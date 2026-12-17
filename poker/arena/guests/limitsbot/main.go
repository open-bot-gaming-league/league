// Command limitsbot is a six-seat session load fixture.
package main

import (
	"fmt"
	"io/fs"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

const (
	pageStride = 4096
	// seatBytes is what a seat holds, a bot's memory and its data together
	// (session.SeatMemory); runtimeRoom is what the Go runtime needs
	// besides the retained slice to stay under it.
	seatBytes    = 1 << 30
	runtimeRoom  = 16 << 20
	burstEvery   = 10
	steadyRounds = 3_150_000
	burstRounds  = 31_000_000
)

// mode can be set at build time with -ldflags '-X main.mode=burst'.
var mode = "steady"

type bot struct {
	pages []byte
	state uint32
	turn  uint8
	burst bool
}

func touch(p []byte) {
	for i := 0; i < len(p); i += pageStride {
		p[i] = byte(i/pageStride%251 + 1)
	}
}

func newBot() (sdk.Bot, error) {
	if mode != "steady" && mode != "burst" {
		return nil, fmt.Errorf("limitsbot: unknown mode %q", mode)
	}
	data, err := dataBytes(os.DirFS("/data"))
	if err != nil {
		return nil, err
	}
	n, err := retained(data)
	if err != nil {
		return nil, err
	}
	pages := make([]byte, n)
	touch(pages)
	return &bot{pages: pages, state: 1, burst: mode == "burst"}, nil
}

// retained is how much the bot keeps beside data bytes of data: all its
// seat leaves it, less the runtime's room.
func retained(data int64) (int, error) {
	n := seatBytes - runtimeRoom - data
	if n < pageStride {
		return 0, fmt.Errorf("limitsbot: %d bytes of data leave no room to retain anything in a %d MiB seat", data, seatBytes>>20)
	}
	return int(n), nil
}

// dataBytes is the size of every file in its data (absent or unreadable root: 0).
func dataBytes(data fs.FS) (int64, error) {
	var n int64
	err := fs.WalkDir(data, ".", func(name string, d fs.DirEntry, err error) error {
		if err != nil {
			if name == "." {
				// An absent or unreadable data root gives the bot no data.
				return fs.SkipAll
			}
			return err
		}
		if d.IsDir() {
			return nil
		}
		info, err := fs.Stat(data, name)
		if err != nil {
			return err
		}
		n += info.Size()
		return nil
	})
	return n, err
}

func (b *bot) rounds() int {
	if !b.burst {
		return steadyRounds
	}
	b.turn++
	if b.turn < burstEvery {
		return 0
	}
	b.turn = 0
	return burstRounds
}

// burn is a deterministic serial recurrence. Its result is carried to
// the next decision and used to dirty one retained page.
func burn(x uint32, n int) uint32 {
	for i := 0; i < n; i++ {
		x ^= x << 13
		x ^= x >> 17
		x ^= x << 5
	}
	return x
}

func (b *bot) Act(s sdk.State) sdk.Action {
	b.state = burn(b.state, b.rounds())
	b.pages[int(b.state%uint32(len(b.pages)/pageStride))*pageStride] = byte(b.state%251 + 1)
	return s.CheckOrCall()
}

func init() { wasmbot.Register(newBot) }
func main() {}

// Stats its data mount at load, as a bot that sums or lists its data
// does, and refuses to start if that fails, or if a file it was not
// given (/data/x) is there. It plays check or call.
package main

import (
	"errors"
	"fmt"
	"io/fs"
	"os"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

type bot struct{}

func (bot) Act(s sdk.State) sdk.Action { return s.CheckOrCall() }

func init() {
	wasmbot.Register(func() (sdk.Bot, error) {
		info, err := os.Stat("/data")
		if err != nil {
			return nil, err
		}
		if !info.IsDir() {
			return nil, fmt.Errorf("/data is not a folder")
		}
		if _, err := os.Stat("/data/x"); !errors.Is(err, fs.ErrNotExist) {
			return nil, fmt.Errorf("/data/x: %v, want not exist", err)
		}
		entries, err := os.ReadDir("/data")
		if err != nil {
			return nil, err
		}
		fmt.Printf("data: %d entries\n", len(entries))
		return bot{}, nil
	})
}

func main() {}

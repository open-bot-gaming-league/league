// The neural six-max player as a wasm bot. Its weights (about 19 MB) are
// kept outside the repository: the data directory holds pilot1.bin, which
// must hash to WeightsSHA256.
package main

import (
	"fmt"
	"os"

	"github.com/open-bot-gaming-league/league/poker/arena/guests/pilot1/nn"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot"
)

// WeightsSHA256 is the sha256 of the weights this bot plays.
const WeightsSHA256 = "80f89814bc78845fde40aecf624610b10e72171bf635aa3abe190712d290ae57"

func init() {
	wasmbot.Register(func() (sdk.Bot, error) {
		data, err := os.ReadFile("/data/pilot1.bin")
		if err != nil {
			return nil, err
		}
		net, err := nn.Load(data, WeightsSHA256)
		if err != nil {
			return nil, err
		}
		return sixMax{nn.New(net)}, nil
	})
}

// sixMax ends the bot at a table of more than six chairs, which its
// encoding cannot show: it exits, so the host stands it up, rather than
// play from a state it misreads.
type sixMax struct{ *nn.Bot }

func (b sixMax) Act(s sdk.State) sdk.Action {
	if len(s.Seats) > nn.MaxSeats {
		fmt.Fprintf(os.Stderr, "pilot1 plays tables of at most %d chairs, not %d\n", nn.MaxSeats, len(s.Seats))
		os.Exit(3)
	}
	return b.Bot.Act(s)
}

func main() {}

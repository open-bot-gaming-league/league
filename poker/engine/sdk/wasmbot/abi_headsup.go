//go:build wasip1 && !obgl_ring

package wasmbot

import "github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot/abi"

// A default build is a heads-up bot: the State in the heads-up layout.
const guestABI = abi.VersionHeadsUp

var decodeState = abi.DecodeStateV1

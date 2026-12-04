//go:build wasip1 && obgl_ring

package wasmbot

import "github.com/open-bot-gaming-league/league/poker/engine/sdk/wasmbot/abi"

// Built with -tags obgl_ring, a bot is for ring tables: the State with
// Button and Seats.
const guestABI = abi.Version

var decodeState = abi.DecodeState

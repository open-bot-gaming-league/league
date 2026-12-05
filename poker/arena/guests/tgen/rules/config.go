// Package rules is a rules-engine poker bot: a fixed set of parameters
// (how tight, how aggressive, how often it bluffs, bet sizes per street)
// turned into a move by hand strength, position, stack depth and the
// betting so far. One engine plays many characters; a character is its
// Config.
package rules

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
)

// Config is one character.
type Config struct {
	PreflopTightness  float64 // 0..1: the share of starting hands it folds unopened from early position
	Aggression        float64 // 0..1: how often a playable hand bets or raises rather than calls
	BluffFrequency    float64 // 0..1
	PositionAware     bool    // loosen toward the button
	StackAware        bool    // push or fold at or below ShoveThresholdBB
	TrapMode          bool    // slow-play the strongest hands
	ThreeBetFrequency float64 // 0..1
	ShoveThresholdBB  float64
	Streets           map[string]Street // "flop", "turn", "river"
	// AllIn, if set, decides every call of an all-in by the call's size.
	AllIn *AllInCall `json:",omitempty"`
}

// Street is one street's bet size (a fraction of the pot) and
// continuation-bet rate.
type Street struct {
	BetSize       float64
	CbetFrequency float64
}

// AllInCall answers an all-in the bot can call, as a function of s, the
// call's cost in big blinds (at least 0.5):
//
//   - before the flop, call with a starting hand whose percentile is at
//     least clamp(PreT0 + PreK*ln(s/20), 0, 1);
//   - after it, call when the hand's equity against one random hand on
//     this board is at least clamp(PostE0 + PostK*ln(s/20), 0, 1).
//
// Otherwise fold (or check, where that is free).
type AllInCall struct {
	PreT0, PreK, PostE0, PostK float64
}

var streetNames = [...]string{"flop", "turn", "river"}

// ParseConfig reads a Config from one JSON object and nothing after it.
// Unknown fields (a misspelt name), a missing street and rates outside
// 0..1 are errors. A scalar field left out is its zero value: false, or
// 0 where 0 is in range.
func ParseConfig(data []byte) (Config, error) {
	var c Config
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&c); err != nil {
		return Config{}, fmt.Errorf("rules: config: %w", err)
	}
	if err := dec.Decode(new(json.RawMessage)); err != io.EOF {
		return Config{}, errors.New("rules: config: something follows the JSON object")
	}
	return c, c.Check()
}

// Check reports a config the engine cannot play as written.
func (c Config) Check() error {
	rates := map[string]float64{"PreflopTightness": c.PreflopTightness, "Aggression": c.Aggression,
		"BluffFrequency": c.BluffFrequency, "ThreeBetFrequency": c.ThreeBetFrequency}
	for name, x := range rates {
		if !(x >= 0 && x <= 1) {
			return fmt.Errorf("rules: config: %s %v is not in 0..1", name, x)
		}
	}
	if !(c.ShoveThresholdBB >= 0) {
		return fmt.Errorf("rules: config: ShoveThresholdBB %v is negative", c.ShoveThresholdBB)
	}
	if len(c.Streets) != len(streetNames) {
		return fmt.Errorf("rules: config: Streets has %d entries, want flop, turn and river", len(c.Streets))
	}
	for _, st := range streetNames {
		s, ok := c.Streets[st]
		if !ok {
			return fmt.Errorf("rules: config: no %s in Streets", st)
		}
		if !(s.BetSize > 0) || !(s.CbetFrequency >= 0 && s.CbetFrequency <= 1) {
			return fmt.Errorf("rules: config: %s %+v: BetSize must be positive and CbetFrequency in 0..1", st, s)
		}
	}
	return nil
}

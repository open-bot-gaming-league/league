package search

import (
	"math/rand/v2"
	"testing"
	"time"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The bot keeps to the league's fuel rule: played by the sandbox's rule
// (the bank starts at the ceiling and gains the rate at every decision;
// a decision may spend the lesser of the bank and the ceiling), with a
// clock that counts fuel as the sandbox's does, no decision ever spends
// more than it was given, and the bot spends most of what it is given.
func TestKeepsToTheFuelRule(t *testing.T) {
	for _, rule := range []Fuel{{PerDecision: LeaguePerDecision, Ceiling: LeagueCeiling}, {PerDecision: 20_000_000, Ceiling: LeagueCeiling}} {
		// The sandbox's count of fuel: a decision's first clock read
		// comes after the state is read (about 25,000), each later one
		// after about 8 iterations of the search at their most costly.
		var fuel time.Duration
		fresh := false
		b := New(Config{Fuel: rule, Clock: func() time.Duration {
			if fresh {
				fuel, fresh = fuel+25_000, false
			} else {
				fuel += 400_000
			}
			return fuel
		}})
		hostBank, total, decisions, big := rule.Ceiling, int64(0), 0, int64(0)
		r := rand.New(rand.NewPCG(5, 6))
		for hand := 1; hand <= 300; hand++ {
			h := deal(t, r)
			me := r.IntN(len(h.Seats))
			for !h.Over() {
				seat := h.ToAct()
				s := sdk.RingState(h, hand, seat, 100, r)
				a := sdk.Random{}.Act(s)
				if seat == me {
					hostBank += rule.PerDecision
					given := min(hostBank, rule.Ceiling)
					before := fuel
					fresh = true
					a = b.Act(s)
					used := int64(fuel-before) + 10_000 // the move written, after the bot's last read
					if used > given {
						t.Fatalf("rate %d, decision %d: spent %d of %d given", rule.PerDecision, decisions, used, given)
					}
					hostBank -= used
					total += used
					big = max(big, used)
					decisions++
				}
				if err := sdk.PlayRing(h, a); err != nil {
					t.Fatal(err)
				}
			}
		}
		avg := total / int64(decisions)
		t.Logf("rate %d: %d decisions, %d a decision on average, %d at most", rule.PerDecision, decisions, avg, big)
		if avg < rule.PerDecision/2 || avg > rule.PerDecision+rule.Ceiling/int64(decisions) {
			t.Errorf("rate %d: spent %d a decision on average", rule.PerDecision, avg)
		}
		if big <= 2*rule.PerDecision {
			t.Errorf("rate %d: no decision spent more than %d: nothing banked for big pots", rule.PerDecision, big)
		}
	}
}

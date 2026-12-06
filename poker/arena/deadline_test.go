package arena

import (
	"testing"
	"time"
)

// A deadline never comes early, however late the ticker delivers a tick.
// The engine's epoch reaches k at k ticks after epochStart, or later when
// the ticker is late with it, and a decision starts with the epoch at
// whatever the ticker has delivered by then. A tick delivered late just
// after a decision starts must not count as a tick of the decision's.
func TestDeadlineNeverEarly(t *testing.T) {
	const d = 100 * time.Millisecond
	for _, lag := range []time.Duration{0, time.Millisecond, 4 * time.Millisecond, 9 * time.Millisecond, 25 * time.Millisecond} {
		// reached is when the epoch reaches k: tick 6 is late by lag.
		reached := func(k uint64) time.Duration {
			if k == 6 {
				return time.Duration(k)*tick + lag
			}
			return max(time.Duration(k)*tick, time.Duration(min(k, 6))*tick+lag)
		}
		for from := 50 * time.Millisecond; from < 80*time.Millisecond; from += 250 * time.Microsecond {
			var epoch uint64 // delivered by from
			for reached(epoch+1) <= from {
				epoch++
			}
			stop := reached(epoch + deadlineTicks(from, d, epoch))
			if stop < from+d {
				t.Fatalf("lag %v, from %v: stops %v after it, want %v or more", lag, from, stop-from, d)
			}
			if stop > from+d+tick+lag {
				t.Fatalf("lag %v, from %v: stops %v after it, want about %v", lag, from, stop-from, d)
			}
		}
	}
}

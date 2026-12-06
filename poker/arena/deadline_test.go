package arena

import (
	"sync/atomic"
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

// The ticker raises the epoch to the whole ticks since epochStart, catching
// up after a stall, and never past them: what TestDeadlineNeverEarly takes
// as given.
func TestCatchUpNeverRunsAhead(t *testing.T) {
	var seen atomic.Uint64
	var epoch uint64
	inc := func() {
		if epoch != seen.Load() {
			t.Fatalf("epoch %d raised with %d seen", epoch, seen.Load())
		}
		epoch++
	}
	for _, c := range []struct {
		since time.Duration
		want  uint64
	}{{0, 0}, {tick - 1, 0}, {tick, 1}, {3*tick - 1, 2}, {3 * tick, 3}, {2 * tick, 3}, {12*tick + tick/2, 12}} {
		catchUp(&seen, c.since, inc)
		if epoch != c.want || seen.Load() != c.want {
			t.Fatalf("after %v: epoch %d, seen %d; want %d", c.since, epoch, seen.Load(), c.want)
		}
	}
}

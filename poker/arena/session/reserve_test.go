package session

import "testing"

// A defender's reservation: half again its peak, at least the floor, at
// most what a seat leaves it beside its data, and all of that if it was
// never measured. SeatMemory is 1 GiB.
func TestReserve(t *testing.T) {
	const mib = 1 << 20
	for _, c := range []struct{ peak, data, want uint64 }{
		{0, 0, SeatMemory()}, // never measured
		{10 * mib, 0, DefenderFloor},
		{100 * mib, 0, 150 * mib},
		{682 * mib, 0, 1023 * mib},
		{683 * mib, 0, SeatMemory()}, // half again would pass the seat
		{3 << 30, 0, SeatMemory()},
		{0, 100 * mib, SeatMemory() - 100*mib}, // never measured: all the seat leaves beside its data
		{100 * mib, 100 * mib, 150 * mib},
		{500 * mib, 300 * mib, SeatMemory() - 300*mib}, // half again would pass what its data leaves
		{10 * mib, SeatMemory() - 40*mib, 40 * mib},    // the floor would too
		{10 * mib, SeatMemory(), 0},                    // data that fills the seat leaves nothing
	} {
		if got := Reserve(c.peak, c.data); got != c.want {
			t.Errorf("Reserve(%d MiB, %d MiB data) = %d MiB, want %d MiB", c.peak/mib, c.data/mib, got/mib, c.want/mib)
		}
	}
}

// A challenger's reservation: twice its checked peak, at least the floor,
// at most what a seat leaves it beside its data, and all of that if it was
// never measured.
func TestChallengerReserve(t *testing.T) {
	const mib = 1 << 20
	for _, c := range []struct{ peak, data, want uint64 }{
		{0, 0, SeatMemory()}, // never measured
		{5 * mib, 0, ChallengerFloor},
		{128 * mib, 0, ChallengerFloor},
		{300 * mib, 0, 600 * mib},
		{512 * mib, 0, SeatMemory()}, // twice would pass the seat
		{3 << 30, 0, SeatMemory()},
		{0, 200 * mib, SeatMemory() - 200*mib},
		{300 * mib, 200 * mib, 600 * mib},
		{450 * mib, 200 * mib, SeatMemory() - 200*mib}, // twice would pass what its data leaves
		{5 * mib, SeatMemory() - 100*mib, 100 * mib},   // the floor would pass what its data leaves
	} {
		if got := ChallengerReserve(c.peak, c.data); got != c.want {
			t.Errorf("ChallengerReserve(%d MiB, %d MiB data) = %d MiB, want %d MiB", c.peak/mib, c.data/mib, got/mib, c.want/mib)
		}
	}
}

func TestTables(t *testing.T) {
	const gib = 1 << 30
	small := []uint64{64 << 20, 128 << 20}
	seat := SeatMemory()
	table := seat + 5*128<<20
	measured := uint64(256 << 20) // a challenger measured small: ChallengerReserve's floor
	for _, c := range []struct {
		memory, data uint64
		want, got    int
		challenger   uint64
		defenders    []uint64
	}{
		{8 * gib, 0, 8, int((8*gib - Overhead) / table), seat, small},
		{8 * gib, 2 * gib, 8, int((6*gib - Overhead) / table), seat, small},
		{16 * gib, 0, 3, 3, seat, small},
		{64 * gib, 0, 20, MaxTables, seat, small},
		{16 * gib, 0, 8, 2, seat, []uint64{64 << 20, SeatMemory()}},
		// An 8 GiB job: 5 tables for a challenger never measured, all 8
		// for one measured small.
		{8 * gib, 0, 8, 5, seat, []uint64{78 << 20, 15 << 20}},
		{8 * gib, 0, 8, MaxTables, measured, []uint64{78 << 20, 15 << 20}},
	} {
		got, err := Tables(c.memory, c.data, c.want, c.challenger, c.defenders)
		if err != nil || got != c.got {
			t.Errorf("Tables(%d GiB, %d GiB data, want %d) = %d, %v; want %d", c.memory/gib, c.data/gib, c.want, got, err, c.got)
		}
	}
	for _, c := range [][3]uint64{{2 * gib, 0, 1}, {16 * gib, 0, 0}} {
		if n, err := Tables(c[0], c[1], int(c[2]), seat, small); err == nil {
			t.Errorf("Tables(%d GiB, want %d) = %d, not refused", c[0]/gib, c[2], n)
		}
	}
	if _, err := Tables(16*gib, 0, 1, seat, nil); err == nil {
		t.Error("no defenders, not refused")
	}
}

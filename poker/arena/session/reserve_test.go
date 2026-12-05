package session

import "testing"

func TestReserve(t *testing.T) {
	const mib = 1 << 20
	for peak, want := range map[uint64]uint64{
		0:          SeatMemory(), // never measured
		10 * mib:   DefenderFloor,
		100 * mib:  150 * mib,
		1365 * mib: 2047*mib + mib/2,
		1366 * mib: SeatMemory(), // half again would pass the seat limit
		3 << 30:    SeatMemory(),
	} {
		if got := Reserve(peak); got != want {
			t.Errorf("Reserve(%d MiB) = %d MiB, want %d MiB", peak/mib, got/mib, want/mib)
		}
	}
}

func TestTables(t *testing.T) {
	const gib = 1 << 30
	small := []uint64{64 << 20, 128 << 20}
	table := SeatMemory() + 5*128<<20
	for _, c := range []struct {
		memory, data uint64
		want, got    int
		defenders    []uint64
	}{
		{16 * gib, 0, 8, int((16*gib - Overhead) / table), small},
		{16 * gib, 2 * gib, 8, int((14*gib - Overhead) / table), small},
		{16 * gib, 0, 3, 3, small},
		{64 * gib, 0, 20, MaxTables, small},
		{16 * gib, 0, 8, 1, []uint64{64 << 20, SeatMemory()}},
	} {
		got, err := Tables(c.memory, c.data, c.want, c.defenders)
		if err != nil || got != c.got {
			t.Errorf("Tables(%d GiB, %d GiB data, want %d) = %d, %v; want %d", c.memory/gib, c.data/gib, c.want, got, err, c.got)
		}
	}
	for _, c := range [][3]uint64{{3 * gib, 0, 1}, {16 * gib, 0, 0}} {
		if n, err := Tables(c[0], c[1], int(c[2]), small); err == nil {
			t.Errorf("Tables(%d GiB, want %d) = %d, not refused", c[0]/gib, c[2], n)
		}
	}
	if _, err := Tables(16*gib, 0, 1, nil); err == nil {
		t.Error("no defenders, not refused")
	}
}

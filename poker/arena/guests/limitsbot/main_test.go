package main

import (
	"io/fs"
	"syscall"
	"testing"
)

func TestTouchEveryPage(t *testing.T) {
	p := make([]byte, 257*pageStride+1)
	touch(p)
	for i := 0; i < len(p); i += pageStride {
		if p[i] != byte(i/pageStride%251+1) {
			t.Fatalf("page at %d has %d", i, p[i])
		}
	}
}

func TestBurnSchedule(t *testing.T) {
	a, b := bot{}, bot{burst: true}
	for i := 1; i <= 3*burstEvery; i++ {
		if a.rounds() != steadyRounds {
			t.Fatalf("steady decision %d", i)
		}
		want := 0
		if i%burstEvery == 0 {
			want = burstRounds
		}
		if got := b.rounds(); got != want {
			t.Fatalf("burst decision %d: %d, want %d", i, got, want)
		}
	}
	if burn(1, 0) != 1 || burn(1, 1) != 270369 {
		t.Fatal("unexpected recurrence")
	}
}

func TestUnknownMode(t *testing.T) {
	old := mode
	t.Cleanup(func() { mode = old })
	mode = "unknown"
	if b, err := newBot(); b != nil || err == nil || err.Error() != `limitsbot: unknown mode "unknown"` {
		t.Fatalf("newBot: got bot=%t, err=%v; want unknown-mode refusal", b != nil, err)
	}
}

type unavailableData struct{ err error }

func (d unavailableData) Open(string) (fs.File, error) { return nil, d.err }

func TestUnavailableDataIsEmpty(t *testing.T) {
	for _, err := range []error{fs.ErrNotExist, syscall.EBADF, fs.ErrPermission} {
		n, got := dataBytes(unavailableData{err})
		if n != 0 || got != nil {
			t.Errorf("data directory error %v: got %d bytes, %v; want no data", err, n, got)
		}
	}
}

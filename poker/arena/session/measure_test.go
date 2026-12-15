package session

import (
	"errors"
	"strings"
	"time"

	"testing"
)

// measureHouse is the four animals as house bots.
func measureHouse(t *testing.T) []*Module {
	t.Helper()
	var house []*Module
	for _, a := range animals {
		m, err := LoadModule(a + "=../guests/tgen@../guests/tgen/animals/" + a)
		if err != nil {
			t.Fatal(err)
		}
		house = append(house, m)
	}
	return house
}

// A bot that plays the check's table is measured, the same each time; one
// that stops is not; one that will not start, or runs out of memory, is
// refused. A bot's data is mounted as it is in a
// session (without it, tgen will not start).
func TestMeasure(t *testing.T) {
	house := measureHouse(t)
	tgen := program(t, "tgen")
	m, why, err := Measure(tgen, "../guests/tgen/animals/badger", house)
	peak := m.Peak
	if err != nil || why != "" || peak == 0 || peak >= SeatMemory() {
		t.Fatalf("badger: peak %d, why %q, err %v", peak, why, err)
	}
	if m.Decision <= 0 || m.Decision >= time.Second {
		t.Errorf("badger: %v a decision, on average", m.Decision)
	}
	if again, _, _ := Measure(tgen, "../guests/tgen/animals/badger", house); again.Peak != peak {
		t.Errorf("badger measured %d, then %d", peak, again.Peak)
	}
	var refused *Refused
	if m, why, err := Measure(tgen, "", house); !errors.As(err, &refused) || m != (Measurement{}) || why != "" || !strings.Contains(refused.Reason, "config.json") {
		t.Errorf("tgen without its data: %+v, why %q, err %v; want refused, naming the file it could not open", m, why, err)
	}
	// A bot that starts and then stops (here, a trap) is not refused: it
	// is filed unmeasured.
	if m, why, err := Measure(program(t, "recurse"), "", house); err != nil || m != (Measurement{}) || !strings.Contains(why, "stopped in the check (trap:") {
		t.Errorf("recurse: %+v, why %q, err %v", m, why, err)
	}
	// One that stops near its memory limit saying it ran out is refused,
	// the reason naming what a table gives it.
	if m, why, err := Measure(program(t, "membomb"), "", house); !errors.As(err, &refused) || m != (Measurement{}) || why != "" ||
		refused.Reason != OutOfMemory(0) || !strings.HasPrefix(refused.Reason, "it stopped near its memory limit in the check, saying it ran out of memory") {
		t.Errorf("membomb: %+v, why %q, err %v", m, why, err)
	}
	if _, _, err := Measure(tgen, "", nil); err == nil {
		t.Error("measured with no house bots")
	}
	if _, _, err := Measure(tgen, "no/such/dir", house); err == nil {
		t.Error("measured with data that is not there")
	}
	t.Logf("badger's peak: %d MiB, %v a decision", peak>>20, m.Decision)
}

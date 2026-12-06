package session

import (
	"strings"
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
// whose memory outgrows the check's limit, or that stops, is not; a bot's
// data is mounted as it is in a session (without it, tgen does not load).
func TestMeasure(t *testing.T) {
	house := measureHouse(t)
	tgen := program(t, "tgen")
	peak, why, err := Measure(tgen, "../guests/tgen/animals/badger", house)
	if err != nil || why != "" || peak == 0 || peak >= MeasureLimit {
		t.Fatalf("badger: peak %d, why %q, err %v", peak, why, err)
	}
	if again, _, _ := Measure(tgen, "../guests/tgen/animals/badger", house); again != peak {
		t.Errorf("badger measured %d, then %d", peak, again)
	}
	if peak, why, err := Measure(tgen, "", house); err != nil || peak != 0 || !strings.Contains(why, "stopped in the check") {
		t.Errorf("tgen without its data: peak %d, why %q, err %v", peak, why, err)
	}
	if peak, why, err := Measure(program(t, "membomb"), "", house); err != nil || peak != 0 || !strings.Contains(why, "more than the 512 MiB") {
		t.Errorf("membomb: peak %d, why %q, err %v", peak, why, err)
	}
	if _, _, err := Measure(tgen, "", nil); err == nil {
		t.Error("measured with no house bots")
	}
	if _, _, err := Measure(tgen, "no/such/dir", house); err == nil {
		t.Error("measured with data that is not there")
	}
	t.Logf("badger's peak: %d MiB", peak>>20)
}

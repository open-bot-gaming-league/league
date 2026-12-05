package main

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

// The page's bet sizes (static/sizing.js), run in node: Min and All-in are
// the legal ends exactly, though the grid is 50 chips; a detent or a typed
// size is sent as it is; a gesture's size moves on the grid and stays in
// range. Skipped where there is no node. The file is the ring table's
// (poker/arena/cmd/ringtable/static/sizing.js) byte for byte; see
// TestSizingIsTheRingTables.
func TestSizing(t *testing.T) {
	node, err := exec.LookPath("node")
	if err != nil {
		t.Skip("no node on PATH")
	}
	mod, err := filepath.Abs("static/sizing.js")
	if err != nil {
		t.Fatal(err)
	}
	script := filepath.Join(t.TempDir(), "sizing_test.mjs")
	err = os.WriteFile(script, []byte(`
import assert from 'node:assert/strict';
import { exact, onGrid, stops } from `+"'"+"file://"+filepath.ToSlash(mod)+"'"+`;
const l = { minTo: 226, maxTo: 19974 };
const s = stops(l, 50, [{ c: 180, label: 'below' }, { c: 640, label: '3x' }, { c: 660, label: 'same' }, { c: 19990, label: 'above' }]);
assert.deepEqual(s, [{ c: 226, label: 'Min' }, { c: 650, label: '3x' }, { c: 19974, label: 'All-in' }]);
assert.equal(exact(l, s[0].c), 226);          // Min sends the least raise
assert.equal(exact(l, s.at(-1).c), 19974);    // All-in sends the whole stack
assert.equal(exact(l, 1337), 1337);           // a typed size, to the chip
assert.equal(exact(l, 99999), 19974);
assert.equal(exact(l, 1), 226);
assert.equal(onGrid(l, 50, 240), 250);        // a gesture, on the grid
assert.equal(onGrid(l, 50, 19960), 19950);
assert.equal(onGrid(l, 50, 19990), 19974);    // ... but never past the ends
assert.equal(onGrid(l, 50, 200), 226);
assert.deepEqual(stops({ minTo: 500, maxTo: 500 }, 50, [{ c: 500, label: 'x' }]), [{ c: 500, label: 'Min' }]);
`), 0o644)
	if err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(node, script).CombinedOutput(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
}

// The heads-up table and the ring table size bets the same way: one file,
// copied, since each binary embeds its own static directory. Skipped when
// the ring table's tree is not beside this one.
func TestSizingIsTheRingTables(t *testing.T) {
	ring, err := os.ReadFile("../../../arena/cmd/ringtable/static/sizing.js")
	if os.IsNotExist(err) {
		t.Skip("no ring table tree beside this one")
	}
	if err != nil {
		t.Fatal(err)
	}
	mine, err := os.ReadFile("static/sizing.js")
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(mine, ring) {
		t.Fatal("static/sizing.js differs from the ring table's: change both, or neither")
	}
}

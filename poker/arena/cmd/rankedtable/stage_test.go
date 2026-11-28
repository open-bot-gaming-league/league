package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestStage: each host file is copied once, whatever names it has, and
// the names map to the copies; over the budget nothing is copied.
func TestStage(t *testing.T) {
	src, dir := t.TempDir(), t.TempDir()
	a, b := filepath.Join(src, "a.bin"), filepath.Join(src, "b.bin")
	os.WriteFile(a, []byte("aaaa"), 0o644)
	os.WriteFile(b, []byte("bbbbbb"), 0o644)
	data := map[string]string{"x/a.bin": a, "also-a.bin": a, "b.bin": b}
	staged, r, err := stage(data, dir, 10)
	if err != nil {
		t.Fatal(err)
	}
	if !r.Staged || r.Files != 2 || r.Bytes != 10 || r.Elapsed <= 0 {
		t.Errorf("staged %+v", r)
	}
	if staged["x/a.bin"] != staged["also-a.bin"] || staged["x/a.bin"] == staged["b.bin"] {
		t.Errorf("names to copies: %v", staged)
	}
	for name, host := range data {
		want, _ := os.ReadFile(host)
		got, err := os.ReadFile(staged[name])
		if err != nil || string(got) != string(want) || filepath.Dir(staged[name]) != dir {
			t.Errorf("%s: %s %q (%v), want %q in %s", name, staged[name], got, err, want, dir)
		}
	}

	same, r, err := stage(data, t.TempDir(), 9)
	if err != nil || r.Staged || !strings.Contains(r.Why, "10 bytes, over the staging budget of 9") || same["b.bin"] != b {
		t.Errorf("over the budget: %+v, %v, %v", r, same, err)
	}
	if _, _, err := stage(map[string]string{"gone": filepath.Join(src, "gone")}, dir, 10); err == nil {
		t.Error("staged a file that is not there")
	}
}

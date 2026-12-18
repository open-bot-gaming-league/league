package sdk

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// FindToken: OBGL_TOKEN first, then obgl-token.txt here or in the nearest
// parent that has one, else an error that names both.
func TestFindToken(t *testing.T) {
	root := t.TempDir()
	deep := filepath.Join(root, "a", "b")
	if err := os.MkdirAll(deep, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Chdir(deep)
	t.Setenv("OBGL_TOKEN", "")
	if _, err := FindToken(); err == nil || !strings.Contains(err.Error(), "OBGL_TOKEN") || !strings.Contains(err.Error(), TokenFile) {
		t.Fatalf("no token anywhere: %v", err)
	}
	if _, err := TableFromEnv(); err == nil {
		t.Fatal("TableFromEnv at the league with no token: no error")
	}
	if err := os.WriteFile(filepath.Join(root, TokenFile), []byte("obgl_pt_from_root\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got, err := FindToken(); err != nil || got != "obgl_pt_from_root" {
		t.Fatalf("a parent's file: %q, %v", got, err)
	}
	if err := os.WriteFile(filepath.Join(root, "a", TokenFile), []byte("  obgl_pt_nearer\r\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got, _ := FindToken(); got != "obgl_pt_nearer" {
		t.Fatalf("the nearest file first: %q", got)
	}
	t.Setenv("OBGL_TOKEN", "obgl_pt_from_env")
	if got, _ := FindToken(); got != "obgl_pt_from_env" {
		t.Fatalf("OBGL_TOKEN before any file: %q", got)
	}
	tab, err := TableFromEnv()
	if err != nil || tab.Token != "obgl_pt_from_env" || tab.URL != LeagueTable {
		t.Fatalf("TableFromEnv: %+v, %v", tab, err)
	}
	t.Setenv("OBGL_TOKEN", "")
	if err := os.WriteFile(filepath.Join(root, "a", TokenFile), []byte("\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := FindToken(); err == nil || !strings.Contains(err.Error(), "empty") {
		t.Fatalf("an empty file: %v", err)
	}
}

// FindToken names a misnamed token file on its way (a second download, a
// rename with the extension hidden) and says to rename it, never reading it;
// beside an obgl-token.txt it refuses both.
func TestFindTokenNamesAMisnamedFile(t *testing.T) {
	for _, name := range []string{"obgl-token (1).txt", "obgl-token(2).txt", "obgl-token-1.txt", "obgl-token.txt.txt"} {
		root := t.TempDir()
		deep := filepath.Join(root, "a")
		if err := os.MkdirAll(deep, 0o755); err != nil {
			t.Fatal(err)
		}
		t.Chdir(deep)
		t.Setenv("OBGL_TOKEN", "")
		if err := os.WriteFile(filepath.Join(root, name), []byte("obgl_pt_misnamed\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		got, err := FindToken()
		if got != "" || err == nil || !strings.Contains(err.Error(), filepath.Join(root, name)) ||
			!strings.Contains(err.Error(), "rename it to "+TokenFile) {
			t.Fatalf("%s: %q, %v", name, got, err)
		}
	}
	// The usual second download: the old file is in the folder, the new one lands beside it as "(1)".
	for _, here := range []string{"", "a"} {
		root := t.TempDir()
		deep := filepath.Join(root, "a")
		if err := os.MkdirAll(deep, 0o755); err != nil {
			t.Fatal(err)
		}
		t.Chdir(deep)
		t.Setenv("OBGL_TOKEN", "")
		dir := filepath.Join(root, here)
		for name, token := range map[string]string{TokenFile: "obgl_pt_old\n", "obgl-token (1).txt": "obgl_pt_new\n"} {
			if err := os.WriteFile(filepath.Join(dir, name), []byte(token), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		got, err := FindToken()
		if got != "" || err == nil || !strings.Contains(err.Error(), filepath.Join(dir, TokenFile)) ||
			!strings.Contains(err.Error(), filepath.Join(dir, "obgl-token (1).txt")) || !strings.Contains(err.Error(), "newest") {
			t.Fatalf("both files in %q: %q, %v", here, got, err)
		}
	}
	for _, name := range []string{"obgl-token (1).txt.bak", "my-obgl-token (1).txt", "obgl-token (x).txt"} {
		root := t.TempDir()
		t.Chdir(root)
		t.Setenv("OBGL_TOKEN", "")
		if err := os.WriteFile(filepath.Join(root, name), []byte("obgl_pt_x\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := FindToken(); err == nil || strings.Contains(err.Error(), name) {
			t.Fatalf("%s is not the token file misnamed: %v", name, err)
		}
	}
}

// A refusal of a submit key says itself how to get another: the program
// token's hint is for a program token's refusals only.
func TestARefusedSubmitKeyIsNotToldToMakeAProgramToken(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
		w.Write([]byte(`{"error": "that submit key has expired"}`))
	}))
	defer srv.Close()
	for token, hint := range map[string]bool{SubmitKeyPrefix + "x": false, "obgl_pt_x": true} {
		_, err := (&Table{URL: srv.URL + "/table/", Token: token}).Submission(context.Background(), "0123456789abcdef0123456789abcdef")
		var te *TableError
		if !errors.As(err, &te) || te.Status != http.StatusUnauthorized || !strings.Contains(err.Error(), "that submit key has expired") {
			t.Fatalf("%s: %v", token, err)
		}
		if got := strings.Contains(err.Error(), "make a program token"); got != hint {
			t.Fatalf("%s: program token hint %v, want %v: %v", token, got, hint, err)
		}
	}
}

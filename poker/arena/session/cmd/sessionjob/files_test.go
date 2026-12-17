package main

import (
	"context"
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

// fakeFiles serves gs:// names from local files, and counts the
// downloads.
type fakeFiles struct {
	mu    sync.Mutex
	local map[string]string // "bucket/name" -> a local file
	got   map[string]int
	first func() // called before the first download, if set
}

func (f *fakeFiles) note(k string) {
	f.mu.Lock()
	if f.first != nil {
		f.first()
		f.first = nil
	}
	f.got[k]++
	f.mu.Unlock()
}

func (f *fakeFiles) Download(_ context.Context, bucket, name, path string) error {
	f.note(bucket + "/" + name)
	src, ok := f.local[bucket+"/"+name]
	if !ok {
		return fmt.Errorf("no gs://%s/%s", bucket, name)
	}
	b, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	os.MkdirAll(filepath.Dir(path), 0o755)
	return os.WriteFile(path, b, 0o644)
}

type published struct {
	mu   sync.Mutex
	msgs []map[string]string
	data [][]byte
}

func (p *published) Publish(_ context.Context, data []byte, attrs map[string]string, _ string) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.msgs, p.data = append(p.msgs, attrs), append(p.data, data)
	return nil
}

const guests = "../../../guests/"

var tgen struct {
	once sync.Once
	path string
	err  error
}

// tgenWasm is tgen's ring module, built once for the tests.
func tgenWasm(t *testing.T) string {
	t.Helper()
	tgen.once.Do(func() {
		b, err := session.Build(guests + "tgen")
		if err != nil {
			tgen.err = err
			return
		}
		dir, _ := os.MkdirTemp("", "sessionjob-test-")
		tgen.path = filepath.Join(dir, "tgen.wasm")
		tgen.err = os.WriteFile(tgen.path, b, 0o644)
	})
	if tgen.err != nil {
		t.Fatal(tgen.err)
	}
	return tgen.path
}

// queued is a plan of x tables of the animals at hand cap hands, the run
// request's places of its modules and data, and the files they name.
func queued(t *testing.T, x, hands int) (session.Plan, request, *fakeFiles) {
	t.Helper()
	wasm := tgenWasm(t)
	files := &fakeFiles{local: map[string]string{}, got: map[string]int{}}
	req := request{V: 1, Modules: map[string]string{}, Data: map[string]map[string]string{}}
	var es []session.Entrant
	for _, a := range []string{"badger", "jaguar", "cheetah", "anglerfish"} {
		m, err := session.Load(a, wasm, guests+"tgen/animals/"+a)
		if err != nil {
			t.Fatal(err)
		}
		es = append(es, m.Entrant)
		req.Modules[m.Module] = "gs://bots/modules/" + m.Module
		files.local["bots/modules/"+m.Module] = wasm
		putData(t, &req, files, m.Data, guests+"tgen/animals/"+a)
	}
	p, err := session.NewPlan("sess-1", 7, x, es[0], es[1:])
	if err != nil {
		t.Fatal(err)
	}
	p.HandCap = hands
	return p, req, files
}

// putData puts each file under dir in the bucket as the bots' bucket
// keeps a coach's files, by its sha256, and lists it under its path for
// the data sha.
func putData(t *testing.T, msg *request, files *fakeFiles, sha, dir string) {
	t.Helper()
	list := map[string]string{}
	err := filepath.WalkDir(dir, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		b, err := os.ReadFile(p)
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(dir, p)
		obj := fmt.Sprintf("bots/data/%x", sha256.Sum256(b))
		files.local[obj], list[filepath.ToSlash(rel)] = p, "gs://"+obj
		return nil
	})
	if err != nil || len(list) == 0 {
		t.Fatalf("data %s: %v, %d files", dir, err, len(list))
	}
	msg.Data[sha] = list
}

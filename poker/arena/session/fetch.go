package session

import (
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// Source brings a bot's file from where its caller keeps it (from: a
// bucket's object for a session job, a signed URL for the ring table) to
// path, a new file.
type Source interface {
	Fetch(ctx context.Context, from, path string) error
}

// Where is where a bot's files are: its module, each of its data's files
// at its path in the bot's data folder, and the artifact the league made
// of its module when it checked it ("" for none).
type Where struct {
	Module string
	Data   map[string]string
	Native string
}

// Want is a bot to load: the entrant it must be (its name, its module's
// and its data's shas), where its files are, and whether it is the
// house's (Image): only a house bot loads the image's artifacts. Any other
// loads from the league's artifact of its module (From.Native) if one is
// given and comes down, and is compiled from its wasm if not.
type Want struct {
	Entrant
	From  Where
	Image bool
}

// Loaded is a Want's bot, or why it did not load.
type Loaded struct {
	*Module
	Err error
}

// Fetcher loads bots from a Source: Fetch.
type Fetcher struct {
	Source Source
	// Work is where the files are kept, by sha: modules/<sha>.wasm,
	// data/<sha>/ and native/<sha>.native. A file is put there only once
	// it came down whole and, for a module or data, matched its sha, so one
	// found there is used as it is.
	Work string
	// Image is the image's directory of house artifacts (LoadTrusted), ""
	// for none: every house module is compiled.
	Image string
	// Ready is how many programs no loaded bot holds (LetGo) stay
	// compiled, ready to seat again: the least recently let go beyond it
	// are dropped, and compiled again if wanted again.
	Ready int
	Now   func() time.Time
	Log   *slog.Logger
}

// Fetch loads wants: first it brings down every file they need, each sha
// once, refusing a module or data whose sha is not the one wanted before
// anything is compiled; then it compiles their modules, each distinct one
// once and all at the same time. Each bot's times are logged in a "bot"
// line: when its fetch started, when its files were down, when it was
// loaded, and which artifact it was given ("image", "league" or "none").
// A bot that does not load is its own Loaded's Err: the others load.
func (f Fetcher) Fetch(ctx context.Context, wants []Want) []Loaded {
	start := f.Now()
	out := make([]Loaded, len(wants))
	type down struct {
		wasm         []byte
		files        arena.Files
		native       string // the directory of its artifact, "" if none
		from         string
		began, ended time.Time
	}
	got := make([]down, len(wants))
	modules := map[string][]byte{}   // by sha: each module comes down once
	data := map[string]arena.Files{} // likewise each data
	failed := map[string]error{}     // a sha that did not come down
	for i, w := range wants {
		began := f.Now()
		wasm, err := f.module(ctx, w, modules, failed)
		if err != nil {
			out[i].Err = fmt.Errorf("session: %s's module: %w", w.Name, err)
			continue
		}
		var files arena.Files
		if w.Data != "" {
			if files, err = f.data(ctx, w, data, failed); err != nil {
				out[i].Err = fmt.Errorf("session: %s's data: %w", w.Name, err)
				continue
			}
		}
		native, from := "", "none"
		switch {
		case w.Image && f.Image != "":
			native, from = f.Image, "image"
		case !w.Image && w.From.Native != "":
			if dir, err := f.native(ctx, w); err != nil {
				f.Log.Warn("the league's artifact did not come down, so the bot is compiled", "name", w.Name, "module", w.Module, "err", err.Error())
			} else {
				native, from = dir, "league"
			}
		}
		got[i] = down{wasm: wasm, files: files, native: native, from: from, began: began, ended: f.Now()}
	}
	compiling := f.Now()
	var wg sync.WaitGroup
	for i, w := range wants {
		if out[i].Err != nil {
			continue
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			d := got[i]
			m, err := build(w.Name, d.wasm, d.files, w.Data, d.native)
			if err != nil {
				out[i].Err = err
				return
			}
			loaded := f.Now()
			f.Log.Info("bot", "name", w.Name, "module", w.Module, "artifact", d.from, "precompiled", m.Precompiled,
				"fetch_start", stamp(d.began), "fetched", stamp(d.ended), "loaded", stamp(loaded),
				"fetch_ms", d.ended.Sub(d.began).Milliseconds(), "load_ms", loaded.Sub(compiling).Milliseconds())
			out[i].Module = m
		}()
	}
	wg.Wait()
	n := 0
	for _, l := range out {
		if l.Err == nil {
			n++
		}
	}
	f.Log.Info("bots ready", "bots", n, "of", len(wants), "ms", f.Now().Sub(start).Milliseconds())
	return out
}

// module is w's module's bytes: from Work if it is there, else brought
// down and checked against its sha first.
func (f Fetcher) module(ctx context.Context, w Want, done map[string][]byte, failed map[string]error) ([]byte, error) {
	if b, ok := done[w.Module]; ok {
		return b, nil
	}
	if err, ok := failed[w.Module]; ok {
		return nil, err
	}
	b, err := f.getModule(ctx, w)
	if err != nil {
		failed[w.Module] = err
		return nil, err
	}
	done[w.Module] = b
	return b, nil
}

func (f Fetcher) getModule(ctx context.Context, w Want) ([]byte, error) {
	if !isSHA(w.Module) {
		return nil, fmt.Errorf("%q is not a module sha", w.Module)
	}
	path := filepath.Join(f.Work, "modules", w.Module+".wasm")
	if w.From.Module == "" {
		if b, err := os.ReadFile(path); err == nil {
			return b, nil
		}
		return nil, fmt.Errorf("no place given for module %s", w.Module)
	}
	if err := once(path, func() error { return f.downModule(ctx, w, path) }); err != nil {
		return nil, err
	}
	return os.ReadFile(path)
}

// downModule brings w's module down to path, checked against its sha,
// unless it is there already.
func (f Fetcher) downModule(ctx context.Context, w Want, path string) error {
	if _, err := os.Stat(path); err == nil {
		return nil
	}
	start := f.Now()
	tmp, err := f.temp("modules")
	if err != nil {
		return err
	}
	defer os.Remove(tmp)
	if err := f.Source.Fetch(ctx, w.From.Module, tmp); err != nil {
		return err
	}
	b, err := os.ReadFile(tmp)
	if err != nil {
		return err
	}
	if sha := ModuleSHA(b); sha != w.Module {
		return fmt.Errorf("it came down as module %s, not %s", sha, w.Module)
	}
	if err := os.Rename(tmp, path); err != nil {
		return err
	}
	f.Log.Info("fetched", "sha", w.Module, "bytes", len(b), "ms", f.Now().Sub(start).Milliseconds())
	return nil
}

// data is w's data files: from Work if they are there, else brought down
// into a folder of their own and checked against their sha first.
func (f Fetcher) data(ctx context.Context, w Want, done map[string]arena.Files, failed map[string]error) (arena.Files, error) {
	if files, ok := done[w.Data]; ok {
		return files, nil
	}
	if err, ok := failed[w.Data]; ok {
		return nil, err
	}
	files, err := f.getData(ctx, w)
	if err != nil {
		failed[w.Data] = err
		return nil, err
	}
	done[w.Data] = files
	return files, nil
}

func (f Fetcher) getData(ctx context.Context, w Want) (arena.Files, error) {
	if !isSHA(w.Data) {
		return nil, fmt.Errorf("%q is not a data sha", w.Data)
	}
	dir := filepath.Join(f.Work, "data", w.Data)
	if len(w.From.Data) == 0 {
		if _, err := os.Stat(dir); err == nil {
			return dataFiles(dir)
		}
		return nil, fmt.Errorf("no files given for data %s", w.Data)
	}
	if err := once(dir, func() error { return f.downData(ctx, w, dir) }); err != nil {
		return nil, err
	}
	return dataFiles(dir)
}

// downData brings w's data down into dir, checked against its sha, unless
// it is there already.
func (f Fetcher) downData(ctx context.Context, w Want, dir string) error {
	if _, err := os.Stat(dir); err == nil {
		return nil
	}
	start := f.Now()
	if err := os.MkdirAll(filepath.Dir(dir), 0o755); err != nil {
		return err
	}
	tmp, err := os.MkdirTemp(filepath.Dir(dir), "part-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	var n int64
	for p, from := range w.From.Data {
		if !fs.ValidPath(p) || p == "." {
			return fmt.Errorf("data %s: %q is not a path inside its folder", w.Data, p)
		}
		to := filepath.Join(tmp, filepath.FromSlash(p))
		if err := os.MkdirAll(filepath.Dir(to), 0o755); err != nil {
			return err
		}
		if err := f.Source.Fetch(ctx, from, to); err != nil {
			return fmt.Errorf("data %s, %s: %w", w.Data, p, err)
		}
		info, err := os.Stat(to)
		if err != nil {
			return err
		}
		n += info.Size()
	}
	files, err := dataFiles(tmp)
	if err != nil {
		return err
	}
	if sha, err := DataSHA(files); err != nil || sha != w.Data {
		return fmt.Errorf("it came down as data %s, not %s (%v)", sha, w.Data, err)
	}
	if err := os.Rename(tmp, dir); err != nil {
		return err
	}
	f.Log.Info("fetched", "sha", w.Data, "files", len(w.From.Data), "bytes", n, "ms", f.Now().Sub(start).Milliseconds())
	return nil
}

// native brings down the league's artifact of w's module, into a
// directory of its own: a coach's files never land in it, nor the image's
// artifacts. An artifact for another wasmtime, target or module is not
// used when the module loads (it is compiled), so it is not checked here.
func (f Fetcher) native(ctx context.Context, w Want) (string, error) {
	dir := filepath.Join(f.Work, "native")
	path := filepath.Join(dir, w.Module+".native")
	return dir, once(path, func() error {
		if _, err := os.Stat(path); err == nil {
			return nil
		}
		tmp, err := f.temp("native")
		if err != nil {
			return err
		}
		defer os.Remove(tmp)
		if err := f.Source.Fetch(ctx, w.From.Native, tmp); err != nil {
			return err
		}
		return os.Rename(tmp, path)
	})
}

// LetGo says m, a bot Fetch loaded, is done with: no bot started from it
// runs any more. Once nothing else Fetch or Load loaded holds its program,
// the program is kept ready among the last Ready let go; the least recently let go beyond them are
// dropped, and compiled again if wanted again. Each loaded bot is let go
// of once: again does nothing.
func (f Fetcher) LetGo(m *Module) {
	if m == nil {
		return
	}
	got := m.program
	m.program = cached{}
	for _, k := range compiled.letGo(got, f.Ready) {
		f.Log.Info("program dropped", "key", k)
	}
}

// Release deletes what Fetch keeps in Work of a module and of a data
// ("" for none): their files and the league's artifact of the module. One
// wanted again is brought down again; the module's program is let go of
// apart (LetGo). The caller says when nothing needs them: a Fetch of
// either still under way, or a bot loaded from them still running (a bot
// reads its data as it plays), must not have them deleted from under it.
func (f Fetcher) Release(module, data string) error {
	if f.Work == "" {
		return nil
	}
	var errs []error
	if isSHA(module) {
		for _, p := range []string{filepath.Join(f.Work, "modules", module+".wasm"), filepath.Join(f.Work, "native", module+".native")} {
			if err := os.Remove(p); err != nil && !errors.Is(err, fs.ErrNotExist) {
				errs = append(errs, err)
			}
		}
	}
	if isSHA(data) {
		errs = append(errs, os.RemoveAll(filepath.Join(f.Work, "data", data)))
	}
	return errors.Join(errs...)
}

// temp is the name of a new file in Work's folder sub, for a file coming
// down: renamed into place once it is whole and checked.
func (f Fetcher) temp(sub string) (string, error) {
	dir := filepath.Join(f.Work, sub)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	t, err := os.CreateTemp(dir, "part-")
	if err != nil {
		return "", err
	}
	t.Close()
	os.Remove(t.Name()) // the Source makes it new
	return t.Name(), nil
}

// fetching is the files coming down in this process, by the path they
// go to: a second load that needs one waits for it rather than bring it
// down again (the ring table loads each seat change apart).
var fetching = struct {
	mu sync.Mutex
	at map[string]*inFlight
}{at: map[string]*inFlight{}}

type inFlight struct {
	done chan struct{}
	err  error
}

// once runs get to bring the file at path down, unless another load is
// bringing it down already: then it waits for that one, and has its error.
func once(path string, get func() error) error {
	fetching.mu.Lock()
	if f, ok := fetching.at[path]; ok {
		fetching.mu.Unlock()
		<-f.done
		return f.err
	}
	f := &inFlight{done: make(chan struct{})}
	fetching.at[path] = f
	fetching.mu.Unlock()
	f.err = get()
	fetching.mu.Lock()
	delete(fetching.at, path)
	fetching.mu.Unlock()
	close(f.done)
	return f.err
}

// isSHA says whether s is a sha as a module's or data's is named: 64 hex
// digits, lower case, safe as a file name.
func isSHA(s string) bool {
	b, err := hex.DecodeString(s)
	return err == nil && len(b) == 32 && hex.EncodeToString(b) == s
}

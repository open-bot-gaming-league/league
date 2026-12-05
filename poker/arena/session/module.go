package session

import (
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/arena"
)

// Module is a bot compiled once, to seat as often as a session or a ring
// table needs it: its name, its shas, and its data.
type Module struct {
	Entrant
	prog *arena.Program
	data fs.FS
}

// LoadModule reads a bot given as Name=path or Name=path@datadir: path is
// a ring module's .wasm file or a Go bot's package directory (built here
// as a ring module); datadir, if given, is the bot's data.
func LoadModule(spec string) (*Module, error) {
	name, path, ok := strings.Cut(spec, "=")
	if !ok || name == "" || path == "" {
		return nil, fmt.Errorf("session: %q is not Name=path or Name=path@datadir", spec)
	}
	path, dataDir, _ := strings.Cut(path, "@")
	var wasm []byte
	var err error
	if strings.HasSuffix(path, ".wasm") {
		wasm, err = os.ReadFile(path)
	} else {
		wasm, err = Build(path)
	}
	if err != nil {
		return nil, fmt.Errorf("session: %s: %w", name, err)
	}
	m := &Module{Entrant: Entrant{Name: name, Module: ModuleSHA(wasm)}}
	if m.prog, err = arena.Compile(wasm); err != nil {
		return nil, fmt.Errorf("session: %s: %w", name, err)
	}
	if dataDir != "" {
		files, err := dataFiles(dataDir)
		if err == nil {
			m.Data, err = DataSHA(files)
		}
		if err != nil {
			return nil, fmt.Errorf("session: %s's data: %w", name, err)
		}
		m.data = files
	}
	return m, nil
}

// dataFiles lists a data directory's files once, as the mount a seat is
// given, so the bot reads exactly the files DataSHA hashes and no others.
// The directory may be a link. A link to a file inside it is followed, as reading it would; a link to a folder,
// or anything else that isn't a file or a folder, is an error. The files
// must not change while the module is in use: they are read when read.
func dataFiles(dir string) (arena.Files, error) {
	dir, err := filepath.EvalSymlinks(dir) // the directory itself may be a link
	if err != nil {
		return nil, err
	}
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		return nil, fmt.Errorf("%s is not a directory", dir)
	}
	files := arena.Files{}
	err = filepath.WalkDir(dir, func(host string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		rel, err := filepath.Rel(dir, host)
		if err != nil {
			return err
		}
		if d.Type()&fs.ModeSymlink != 0 {
			info, err := os.Stat(host)
			if err != nil {
				return err
			}
			if !info.Mode().IsRegular() {
				return fmt.Errorf("%s links to something that isn't a file", rel)
			}
		} else if !d.Type().IsRegular() {
			return fmt.Errorf("%s is neither a file nor a folder", rel)
		}
		files[filepath.ToSlash(rel)] = host
		return nil
	})
	return files, err
}

// Start loads the bot for a ring seat (Seat).
func (m *Module) Start() (*arena.Bot, error) { return Seat(m.prog, m.data) }

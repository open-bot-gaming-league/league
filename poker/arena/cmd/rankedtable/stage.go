package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"time"
)

// Staging: a submitted bot's data files are on the bots bucket's mount,
// where a read the page cache does not hold goes to Cloud Storage. A bot
// reads its data at random, a few bytes at a time, and each such read
// fetched about 1 MB from the bucket (one ranked table: 68.5 GB sent for
// 443 MB of data, its cold pairs 16x slower than its warm ones). So before
// play the challenger's files are copied, front to back, once, to a local
// folder, and the table reads the copy.
//
// The local folder is in the job's memory on Cloud Run (its disk is
// in-memory), so the copy shares the task's 20 GiB with the bots: hence the
// budget (-stage-max, default 4 GiB). A bot over it plays from the mount,
// slowly. The runner (mcp/ranked.py) stages into its table's own work
// folder (-stage-dir), which it removes even if rankedtable is killed.

// defaultStageMax is -stage-max's default: 4 GiB.
const defaultStageMax = 4 << 30

// stageResult is what staging did, for its log line.
type stageResult struct {
	Staged  bool          // the files were copied; false: played from where they are
	Why     string        // when not staged: why
	Files   int           // host files (two names of one file count once)
	Bytes   int64         // their size
	Elapsed time.Duration // the copy's
}

// stage copies the host files data names (name -> host path) into dir,
// each host file once, unless they come to more than budget bytes; it
// returns the names mapped to the copies (or data itself, not staged).
func stage(data map[string]string, dir string, budget int64) (map[string]string, stageResult, error) {
	var hosts []string
	for _, host := range data {
		if !slices.Contains(hosts, host) {
			hosts = append(hosts, host)
		}
	}
	slices.Sort(hosts)
	r := stageResult{Files: len(hosts)}
	for _, host := range hosts {
		info, err := os.Stat(host)
		if err != nil {
			return nil, r, err
		}
		r.Bytes += info.Size()
	}
	if r.Bytes > budget {
		r.Why = fmt.Sprintf("%d bytes, over the staging budget of %d", r.Bytes, budget)
		return data, r, nil
	}
	start := time.Now()
	local := map[string]string{}
	for i, host := range hosts {
		to := filepath.Join(dir, fmt.Sprintf("%d-%s", i, filepath.Base(host)))
		if err := copyFile(host, to); err != nil {
			return nil, r, fmt.Errorf("staging %s: %w", host, err)
		}
		local[host] = to
	}
	r.Staged, r.Elapsed = true, time.Since(start)
	staged := map[string]string{}
	for name, host := range data {
		staged[name] = local[host]
	}
	return staged, r, nil
}

// copyFile copies from to to (a new file, read-only), front to back in
// large reads, and checks the copy has the source's size.
func copyFile(from, to string) (err error) {
	in, err := os.Open(from)
	if err != nil {
		return err
	}
	defer in.Close()
	info, err := in.Stat()
	if err != nil {
		return err
	}
	out, err := os.OpenFile(to, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o444)
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, out.Close()) }()
	// Plain 8 MiB reads (the struct hides File.ReadFrom's copy_file_range,
	// whose reads a FUSE mount may split small): sequential and large, as
	// the mount serves best.
	n, err := io.CopyBuffer(out, struct{ io.Reader }{in}, make([]byte, 8<<20))
	if err != nil {
		return err
	}
	if n != info.Size() {
		return fmt.Errorf("copied %d bytes of %d", n, info.Size())
	}
	return nil
}

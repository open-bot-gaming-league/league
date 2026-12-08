// Command cfr6train trains cfr-6's blueprint.
//
//	go run ./sdk/cfr6/cmd/cfr6train -iters 1000000 -workers 12 -out cfr6.bp
package main

import (
	"flag"
	"fmt"
	"os"
	"time"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6/train"
)

func main() {
	cfg := train.DefaultConfig()
	iters := flag.Int64("iters", 1_000_000, "iterations")
	every := flag.Int64("report", 100_000, "report every n iterations")
	out := flag.String("out", "", "blueprint file to write at the end")
	minVisits := flag.Int("min-visits", 1, "drop infosets the traverser visited fewer times")
	ckpt := flag.Int64("checkpoint", 0, "also write OUT.<iterations> every n iterations (a multiple of -report)")
	flag.IntVar(&cfg.Workers, "workers", cfg.Workers, "goroutines")
	flag.Uint64Var(&cfg.Seed, "seed", cfg.Seed, "seed")
	flag.IntVar(&cfg.Capacity, "capacity", cfg.Capacity, "table slots (power of two)")
	flag.Int64Var(&cfg.DiscountEvery, "discount-every", cfg.DiscountEvery, "linear CFR discount period")
	flag.Int64Var(&cfg.LinearUntil, "linear-until", cfg.LinearUntil, "linear CFR until this iteration")
	flag.Int64Var(&cfg.PruneAfter, "prune-after", cfg.PruneAfter, "prune from this iteration")
	flag.Float64Var(&cfg.LimpProb, "limp", cfg.LimpProb, "chance a seat able to limp limps (a chance event)")
	flag.Parse()
	tr := train.New(cfg)
	fmt.Printf("table %d MB, %d workers\n", tr.T.Bytes()>>20, cfg.Workers)
	start := time.Now()
	for tr.Iterations() < *iters {
		t0, i0 := time.Now(), tr.Iterations()
		tr.Run(min(*every, *iters-tr.Iterations()))
		dt := time.Since(t0).Seconds()
		fmt.Printf("iter %d  %.0f it/s  infosets %d  refused %d  elapsed %s\n", tr.Iterations(),
			float64(tr.Iterations()-i0)/dt, tr.T.Used(), tr.T.Refused(), time.Since(start).Round(time.Second))
		if *out != "" && *ckpt > 0 && tr.Iterations()%*ckpt == 0 && tr.Iterations() < *iters {
			path := fmt.Sprintf("%s.%d", *out, tr.Iterations())
			n, err := tr.WriteBlueprint(path, uint32(*minVisits))
			if err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(1)
			}
			fmt.Printf("checkpoint %s: %d infosets\n", path, n)
		}
	}
	if *out != "" {
		n, err := tr.WriteBlueprint(*out, uint32(*minVisits))
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Printf("wrote %s: %d infosets\n", *out, n)
	}
}

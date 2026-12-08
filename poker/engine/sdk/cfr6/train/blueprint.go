package train

import (
	"os"
	"slices"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6"
)

// WriteBlueprint writes the average strategy of every infoset the
// traverser visited at least minVisits times (the current strategy where
// no sum was gathered) and returns how many it wrote.
func (tr *Trainer) WriteBlueprint(path string, minVisits uint32) (int, error) {
	T := tr.T
	type ent struct {
		key uint64
		q   [cfr6.NumActions]uint8
	}
	var es []ent
	for i, k := range T.keys {
		if k == 0 || T.visits[i].Load() < minVisits {
			continue
		}
		var p [cfr6.NumActions]float64
		for a := range p {
			p[a] = float64(T.sum.load(i*cfr6.NumActions + a))
		}
		q, ok := cfr6.Quantize(p)
		if !ok {
			for a := range p {
				p[a] = float64(T.regret.load(i*cfr6.NumActions + a))
			}
			if q, ok = cfr6.Quantize(p); !ok {
				continue
			}
		}
		es = append(es, ent{k, q})
	}
	slices.SortFunc(es, func(a, b ent) int {
		switch {
		case a.key < b.key:
			return -1
		case a.key > b.key:
			return 1
		}
		return 0
	})
	keys := make([]uint64, len(es))
	probs := make([]uint8, 0, len(es)*cfr6.NumActions)
	for i, e := range es {
		keys[i] = e.key
		probs = append(probs, e.q[:]...)
	}
	b, err := cfr6.EncodeBlueprint(cfr6.Header{Iterations: tr.Iterations(), Seed: tr.Cfg.Seed, MinVisits: minVisits}, keys, probs)
	if err != nil {
		return 0, err
	}
	return len(keys), os.WriteFile(path, b, 0o644)
}

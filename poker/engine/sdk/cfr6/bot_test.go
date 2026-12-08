package cfr6_test

import (
	"bytes"
	"math/rand/v2"
	"os"
	"path/filepath"
	"testing"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk/cfr6/train"
)

func smallTrain(t *testing.T, workers int, iters int64) []byte {
	cfg := train.DefaultConfig()
	cfg.Workers, cfg.Capacity, cfg.DiscountEvery, cfg.LinearUntil = workers, 1<<20, 500, 2000
	cfg.PruneAfter = 2000
	tr := train.New(cfg)
	tr.Run(iters)
	path := filepath.Join(t.TempDir(), "bp")
	if _, err := tr.WriteBlueprint(path, 1); err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// One worker and a seed make the same blueprint, byte for byte.
func TestTrainDeterministic(t *testing.T) {
	a, b := smallTrain(t, 1, 3000), smallTrain(t, 1, 3000)
	if !bytes.Equal(a, b) {
		t.Fatal("two single-worker runs with one seed wrote different blueprints")
	}
}

// The bot plays only legal moves, at every stack depth, against random
// players and itself, and the blueprint survives a write and a read.
func TestBotLegal(t *testing.T) {
	bp, err := cfr6.ParseBlueprint(smallTrain(t, 1, 20000))
	if err != nil {
		t.Fatal(err)
	}
	if bp.Header.Infosets == 0 || bp.Header.Abstraction != cfr6.AbstractionID {
		t.Fatalf("header %+v", bp.Header)
	}
	r := rand.New(rand.NewPCG(7, 8))
	bot := cfr6.NewBot(bp)
	for hand := 1; hand <= 3000; hand++ {
		n := 2 + r.IntN(5)
		deck := r.Perm(52)
		cs := make([]engine.Card, engine.RingCards(n))
		for i := range cs {
			cs[i] = engine.Card(deck[i])
		}
		stacks := make([]int, n)
		for i := range stacks {
			stacks[i] = 1 + r.IntN(50000)
		}
		h, err := engine.NewRingHand(stacks, r.IntN(n), 50, 100, cs)
		if err != nil {
			t.Fatal(err)
		}
		for !h.Over() {
			seat := h.ToAct()
			s := sdk.RingState(h, hand, seat, 100, r)
			var a sdk.Action
			if seat%2 == 0 {
				a = bot.Act(s)
			} else {
				a = sdk.Random{}.Act(s)
			}
			if !s.Legal.Allows(a) {
				t.Fatalf("hand %d seat %d: %v is not legal (%+v)", hand, seat, a, s.Legal)
			}
			if err := sdk.PlayRing(h, a); err != nil {
				t.Fatal(err)
			}
		}
	}
	if bot.Decisions == 0 || bot.Fallbacks == bot.Decisions {
		t.Fatalf("decisions %d, fallbacks %d", bot.Decisions, bot.Fallbacks)
	}
	t.Logf("decisions %d, fallbacks %d", bot.Decisions, bot.Fallbacks)
}

func TestBlueprintRefusesOtherAbstraction(t *testing.T) {
	b, err := cfr6.EncodeBlueprint(cfr6.Header{}, []uint64{1, 2}, []uint8{255, 0, 0, 0, 255, 0})
	if err != nil {
		t.Fatal(err)
	}
	bp, err := cfr6.ParseBlueprint(b)
	if err != nil {
		t.Fatal(err)
	}
	if p, ok := bp.Probs(2); !ok || p != [3]uint8{0, 255, 0} {
		t.Fatalf("Probs(2) = %v %v", p, ok)
	}
	if _, ok := bp.Probs(3); ok {
		t.Fatal("found a key that is not there")
	}
	bad := bytes.Replace(b, []byte(cfr6.AbstractionID), []byte("cfr6-v0"), 1)
	if _, err := cfr6.ParseBlueprint(bad); err == nil {
		t.Fatal("read a blueprint of another abstraction")
	}
	if _, err := cfr6.EncodeBlueprint(cfr6.Header{}, []uint64{2, 1}, make([]uint8, 6)); err == nil {
		t.Fatal("encoded keys out of order")
	}
}

func TestQuantize(t *testing.T) {
	for _, p := range [][3]float64{{1, 1, 1}, {0.5, 0.25, 0.25}, {0, 0, 7}, {1e-9, 1, 0}} {
		q, ok := cfr6.Quantize(p)
		if !ok || int(q[0])+int(q[1])+int(q[2]) != 255 {
			t.Fatalf("Quantize(%v) = %v %v", p, q, ok)
		}
	}
	if _, ok := cfr6.Quantize([3]float64{0, -1, 0}); ok {
		t.Fatal("quantized a zero distribution")
	}
}

// TestTrainConcurrent trains on several workers sharing one table, so the
// race detector (go test -race) sees the trainer's concurrent updates.
func TestTrainConcurrent(t *testing.T) {
	if _, err := cfr6.ParseBlueprint(smallTrain(t, 4, 3000)); err != nil {
		t.Fatal(err)
	}
}

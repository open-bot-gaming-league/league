// Package session runs OBGL's 6-max sessions: tables of bots with real
// stacks, each playing a deterministic deal order until a hand cap or a
// cutoff that is only ever applied between hands.
//
// Amounts are integers in hundredths of a big blind. The table's blinds are
// 50/100, so one unit is one chip and 100 units are a big blind.
package session

import (
	"fmt"
	"math/rand/v2"

	"github.com/open-bot-gaming-league/league/poker/arena"
	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// The table's blinds and buy-in, in hundredths of a big blind (chips).
const (
	SmallBlind = 50
	BigBlind   = 100
	BuyIn      = 200 * BigBlind
)

// Faulter is a player that can stop for good, as a wasm bot does
// (arena.Bot): once Fault is not nil it is out, and the table stands it up
// at the end of the hand.
type Faulter interface {
	Fault() *arena.Fault
}

// Config is one table.
type Config struct {
	Seed    uint64
	Players []sdk.Bot // 2 to 9; a seat's index is its chair
	// Challenger is the chair of the bot the table is for. If it faults
	// the table ends after that hand; every other seat is a defender, and a
	// defender that faults stands up and Replace fills its chair.
	Challenger int
	// Replace is the kth replacement defender, from 1. It should depend only
	// on k (and the table's seed), so that a replay seats the same bots. A
	// table whose defenders may fault needs it.
	Replace func(k int) (sdk.Bot, error)
	// HandCap is the most hands the table plays.
	HandCap int
	// Stop, if set, is asked before every hand after the first whether to
	// stop now: the only place a table can be cut off, so a hand once
	// started is always finished. played is the hands played so far.
	Stop func(played int) bool
	// OnHand, if set, is called after every hand.
	OnHand func(HandRecord)
}

// HandRecord is a finished hand.
type HandRecord struct {
	Hand   int
	Button int
	Ring   *engine.RingHand // the hand itself: its log, board and holes
	Net    []int            // each chair's result in the hand
	Stacks []int            // each chair's chips after it, before any rebuy
}

// Entry is one bot's time in a chair: from the hand it sat down for to the
// last it played, with what it bought and what it left with. A seat that
// stands up takes its chips with it.
type Entry struct {
	Chair      int
	Player     sdk.Bot
	Challenger bool
	From, To   int // hands; To < From if it never played one
	Stack      int // chips at the end, or when it stood up
	Bought     int // the first buy-in and every rebuy
	Rebuys     int
	Net        int          // Stack - Bought
	Fault      *arena.Fault // why it stood up, if it did
}

// Result is how a table went.
type Result struct {
	Hands int
	// Stopped is why no more hands were played: "cap", "stop", or "fault"
	// (the challenger faulted). A challenger that faults in the hand that
	// reaches the cap leaves "cap"; its Entry has the Fault.
	Stopped string
	Entries []Entry // every bot that sat at the table, in the order it sat down
}

// Deck is the cards of hand k at a table with this seed: drawn from its
// own stream, so no hand's cards depend on how many hands came before.
func Deck(seed uint64, hand, seats int) []engine.Card {
	p := rand.New(rand.NewPCG(seed, uint64(hand))).Perm(52)
	cs := make([]engine.Card, engine.RingCards(seats))
	for i := range cs {
		cs[i] = engine.Card(p[i])
	}
	return cs
}

// The streams a table's seed feeds: stream 0 places the button, stream k
// (from 1) deals hand k, and stream entryStream+e is the Rand of the table's
// eth entry (from 0: the first players in chair order, then replacements);
// replaceStream+k is the kth replacement's draw (Draw).
const entryStream = 1 << 32

// maxReplace is how many replacements in a row may fail to load before the
// table gives up: a pool that cannot seat a bot is the host's problem.
const maxReplace = 10

// Play plays a table. The caller keeps the players, the replacements
// included (Result.Entries), and closes them.
func Play(cfg Config) (Result, error) {
	n := len(cfg.Players)
	if n < 2 || n > 9 {
		return Result{}, fmt.Errorf("session: a table has 2 to 9 seats, not %d", n)
	}
	if cfg.HandCap < 1 {
		return Result{}, fmt.Errorf("session: hand cap %d", cfg.HandCap)
	}
	if cfg.Challenger < 0 || cfg.Challenger >= n {
		return Result{}, fmt.Errorf("session: challenger chair %d of %d", cfg.Challenger, n)
	}
	t := &table{cfg: cfg, chair: make([]int, n), rands: make([]*rand.Rand, n)}
	for i, p := range cfg.Players {
		t.sit(i, p)
	}
	t.res.Entries[cfg.Challenger].Challenger = true
	button := rand.New(rand.NewPCG(cfg.Seed, 0)).IntN(n)
	t.res.Stopped = "cap"
	for k := 1; k <= cfg.HandCap; k++ {
		// Between hands: a faulted challenger ends the table; then the cutoff;
		// then, only if another hand is coming, faulted defenders stand up and
		// are replaced.
		if c := t.entry(cfg.Challenger); faulted(c.Player) != nil {
			c.Fault = faulted(c.Player)
			t.res.Stopped = "fault"
			break
		}
		if k > 1 && cfg.Stop != nil && cfg.Stop(k-1) {
			t.res.Stopped = "stop"
			break
		}
		if err := t.standUp(k); err != nil {
			return t.result(), err
		}
		stacks := make([]int, n)
		for i := range stacks { // rebuy in place, between hands
			e := t.entry(i)
			if e.Stack == 0 {
				e.Stack = BuyIn
				e.Bought += BuyIn
				e.Rebuys++
			}
			stacks[i] = e.Stack
		}
		h, err := engine.NewRingHand(stacks, button, SmallBlind, BigBlind, Deck(cfg.Seed, k, n))
		if err != nil {
			return t.result(), err
		}
		for !h.Over() {
			seat := h.ToAct()
			p := t.entry(seat).Player
			a := p.Act(sdk.RingState(h, k, seat, BigBlind, t.rands[seat]))
			if err := sdk.PlayRing(h, a); err != nil {
				return t.result(), fmt.Errorf("session: hand %d, seat %d (%T): %w", k, seat, p, err)
			}
		}
		rec := HandRecord{Hand: k, Button: button, Ring: h, Net: make([]int, n), Stacks: make([]int, n)}
		for i, s := range h.Seats {
			e := t.entry(i)
			rec.Stacks[i], rec.Net[i] = s.Stack, s.Stack-stacks[i]
			e.Stack, e.To = s.Stack, k
		}
		t.res.Hands = k
		if cfg.OnHand != nil {
			cfg.OnHand(rec)
		}
		button = (button + 1) % n
	}
	return t.result(), nil
}

type table struct {
	cfg      Config
	res      Result
	chair    []int        // each chair's entry
	rands    []*rand.Rand // each chair's Rand: its entry's
	replaced int
}

func (t *table) entry(chair int) *Entry { return &t.res.Entries[t.chair[chair]] }

// sit seats p in the chair with a buy-in, from the next hand.
func (t *table) sit(chair int, p sdk.Bot) {
	e := len(t.res.Entries)
	t.res.Entries = append(t.res.Entries, Entry{Chair: chair, Player: p, From: t.res.Hands + 1, To: t.res.Hands,
		Stack: BuyIn, Bought: BuyIn})
	t.chair[chair] = e
	t.rands[chair] = rand.New(rand.NewPCG(t.cfg.Seed, entryStream+uint64(e)))
}

// standUp, before hand k, stands up every defender that has faulted and
// seats a replacement, until each chair's bot has not faulted.
func (t *table) standUp(k int) error {
	for i := range t.chair {
		for tries := 0; ; tries++ {
			e := t.entry(i)
			if e.Fault = faulted(e.Player); e.Fault == nil {
				break
			}
			if t.cfg.Replace == nil {
				return fmt.Errorf("session: before hand %d the defender in chair %d faulted (%v), and the table has no replacements", k, i, e.Fault)
			}
			if tries == maxReplace {
				return fmt.Errorf("session: before hand %d, %d replacements in a row for chair %d faulted; the last: %v", k, tries, i, e.Fault)
			}
			t.replaced++
			p, err := t.cfg.Replace(t.replaced)
			if err != nil {
				return fmt.Errorf("session: replacement %d: %w", t.replaced, err)
			}
			t.sit(i, p)
		}
	}
	return nil
}

// faulted is p's Fault, if p can fault.
func faulted(p sdk.Bot) *arena.Fault {
	if f, ok := p.(Faulter); ok {
		return f.Fault()
	}
	return nil
}

// result is the table's Result. A seat that faulted in the last hand
// played has its Fault, though no hand came for it to stand up before.
func (t *table) result() Result {
	r := t.res
	r.Entries = append([]Entry(nil), r.Entries...)
	for i := range r.Entries {
		e := &r.Entries[i]
		e.Net = e.Stack - e.Bought
		if e.Fault == nil {
			e.Fault = faulted(e.Player)
		}
	}
	return r
}

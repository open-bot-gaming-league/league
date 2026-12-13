// Package session runs OBGL's 6-max sessions: tables of bots with real
// stacks, each playing a deterministic deal order until a hand cap or a
// cutoff that is only ever applied between hands.
//
// Amounts are integers in hundredths of a big blind. The table's blinds are
// 50/100, so one unit is one chip and 100 units are a big blind.
package session

import (
	"errors"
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
	// Cap is the most chips a seat has in play: between hands, before the
	// deal, a seat with more moves the excess off the table (Entry.Off).
	Cap = 2 * BuyIn
)

// Faulter is a player that can stop for good, as a wasm bot does
// (arena.Bot): once Fault is not nil it is out, and the table stands it up
// at the end of the hand.
type Faulter interface {
	Fault() *arena.Fault
}

// NoChallenger is Config.Challenger for a table that is for no one bot:
// every chair is a defender.
const NoChallenger = -1

// Config is one table.
type Config struct {
	Seed    uint64
	Players []sdk.Bot // 2 to 9; a seat's index is its chair
	// Challenger is the chair of the bot the table is for, or NoChallenger.
	// If it faults the table ends after that hand; every other seat is a
	// defender, and a defender that faults stands up and Replace fills its
	// chair.
	Challenger int
	// Replace is the kth replacement defender, from 1. It should depend only
	// on k (and the table's seed), so that a replay seats the same bots. A
	// table whose defenders may fault, or that replaces the busted, needs it.
	Replace func(k int) (sdk.Bot, error)
	// Retire, if set, is given each player that stands up, once it has
	// played its last hand and before anything takes its chair: whatever
	// it holds (a sandbox's memory) can go before its replacement starts.
	Retire func(sdk.Bot)
	// ReplaceBusted: a defender left with no chips stands up and Replace
	// fills its chair, unless its moves come by Submit (a person, or an
	// agent playing a seat), which rebuys in place. Without it every seat
	// with no chips rebuys in place.
	ReplaceBusted bool
	// HandCap is the most hands the table plays.
	HandCap int
	// Stop, if set, is asked before every hand after the first whether to
	// stop now: the only place a table can be cut off, so a hand once
	// started is always finished. played is the hands played so far.
	Stop func(played int) bool
	// OnHand, if set, is called after every hand.
	OnHand func(HandRecord)
	// EndOnOutgrowth: a seat, the challenger's or a defender's, that has
	// outgrown its memory (a memory fault) ends the table before the next
	// hand, Stopped "outgrowth", instead of standing up for a replacement.
	// The hand it outgrew in is played out, its seat checking or folding,
	// and counts.
	EndOnOutgrowth bool
}

// HandRecord is a finished hand.
type HandRecord struct {
	Hand   int
	Button int
	Ring   *engine.RingHand // the hand itself: its log, board and holes
	Net    []int            // each chair's result in the hand
	Stacks []int            // each chair's chips after it, before any rebuy
	Off    []int            // each chair's entry's chips off the table as it was played (Entry.Off)
	Seated []int            // each chair's entry: an index into Result.Entries
}

// Entry is one bot's time in a chair: from the hand it sat down for to the
// last it played, with what it bought and what it left with. A seat that
// stands up takes its chips with it, those off the table included.
type Entry struct {
	Chair      int
	Player     sdk.Bot
	Challenger bool
	From, To   int // hands; To < From if it never played one
	Stack      int // chips at the end, or when it stood up
	Bought     int // the first buy-in and every rebuy
	Rebuys     int
	// Off is the chips moved off the table: a seat holding more than Cap
	// between hands keeps Cap in play and moves the rest here, where no pot
	// can reach it. It counts in Net; it never comes back into play.
	Off   int
	Net   int          // Stack + Off - Bought
	Fault *arena.Fault // why it stood up, if it did
}

// Result is how a table went.
type Result struct {
	Hands int
	// Stopped is why no more hands were played: "cap", "stop", "fault"
	// (the challenger faulted), "outgrowth" (a seat outgrew its memory:
	// Config.EndOnOutgrowth), or "error" (a move a player was asked for
	// could not be played, or the table could not seat or deal; Advance
	// returned the error, and the hand it stopped in is not counted). A challenger that faults in the hand that
	// reaches the cap leaves "cap"; its Entry has the Fault.
	Stopped string
	Entries []Entry // every bot that sat at the table, in the order it sat down
}

// Deck is the cards of hand k at a table with this seed: drawn from its
// own stream (seeds.go), so no hand's cards depend on how many hands came
// before.
func Deck(seed uint64, hand, seats int) []engine.Card {
	p := deckStream(seed, uint64(hand)).Perm(52)
	cs := make([]engine.Card, engine.RingCards(seats))
	for i := range cs {
		cs[i] = engine.Card(p[i])
	}
	return cs
}

// maxReplace is how many replacements in a row may fail to load before the
// table gives up: a pool that cannot seat a bot is the host's problem.
const maxReplace = 10

// Submitter is a player whose moves come from outside the table, as a
// person's do. While Submits is true the table does not ask it: Advance
// stops at its decision and Submit plays the move. Once Submits is false
// (it has gone) the table asks its Act like any other player's.
type Submitter interface {
	sdk.Bot
	Submits() bool
}

// ErrStale is Submit's refusal of a move meant for a decision that is not
// the one waiting: another hand, another step, or a seat not to act.
var ErrStale = errors.New("session: not the decision waiting")

// Play plays a table to its end. The caller keeps the players, the
// replacements included (Result.Entries), and closes them. A table with a
// Submitter waiting for a move is an error here: Play has no one to ask.
func Play(cfg Config) (Result, error) {
	t, err := NewTable(cfg)
	if err != nil {
		return Result{}, err
	}
	for !t.Done() {
		if err := t.Advance(); err != nil {
			return t.Result(), err
		}
		if c, ok := t.Waiting(); ok {
			return t.Result(), fmt.Errorf("session: hand %d waits for chair %d, and Play cannot submit its moves", t.k, c)
		}
	}
	return t.Result(), nil
}

// Table is a table played a step at a time: Advance plays until a decision
// that must come by Submit, or the end of a hand; Submit plays that
// decision. Play is Advance until Done. A Table is not safe for concurrent
// use.
type Table struct {
	cfg      Config
	res      Result
	chair    []int        // each chair's entry
	rands    []*rand.Rand // each chair's Rand: its entry's
	pcgs     []*rand.PCG  // the source of each chair's Rand, whose state a Snapshot keeps
	entries  int          // the entries sat so far: the next one's number, which names its Rand
	numbers  []int        // each chair's entry's number
	replaced int
	button   int              // of the next hand
	k        int              // the current hand's number; 0 before the first
	hand     *engine.RingHand // the current hand, or the last one
	stacks   []int            // each chair's chips as the current hand began
	swaps    map[int]sdk.Bot  // a player to seat in a chair before the next hand (Swap)
	done     bool
	err      error // a table that failed stays failed
}

// NewTable seats a table's players and places its button. No hand is
// dealt until the first Advance.
func NewTable(cfg Config) (*Table, error) {
	t, err := table(cfg)
	if err != nil {
		return nil, err
	}
	for i, p := range cfg.Players {
		t.sit(i, p)
	}
	t.challenger()
	t.button = stream(cfg.Seed, "button", 0).IntN(len(cfg.Players))
	return t, nil
}

// table is a table with no one seated yet, if cfg can be one.
func table(cfg Config) (*Table, error) {
	n := len(cfg.Players)
	if n < 2 || n > 9 {
		return nil, fmt.Errorf("session: a table has 2 to 9 seats, not %d", n)
	}
	if cfg.HandCap < 1 {
		return nil, fmt.Errorf("session: hand cap %d", cfg.HandCap)
	}
	if cfg.Challenger != NoChallenger && (cfg.Challenger < 0 || cfg.Challenger >= n) {
		return nil, fmt.Errorf("session: challenger chair %d of %d", cfg.Challenger, n)
	}
	if cfg.ReplaceBusted && cfg.Replace == nil {
		return nil, fmt.Errorf("session: a table that replaces the busted needs Replace")
	}
	t := &Table{cfg: cfg, chair: make([]int, n), rands: make([]*rand.Rand, n), pcgs: make([]*rand.PCG, n),
		numbers: make([]int, n)}
	t.res.Stopped = StopCap
	return t, nil
}

// challenger marks the challenger's entry, if the table has one.
func (t *Table) challenger() {
	if t.cfg.Challenger != NoChallenger {
		t.res.Entries[t.chair[t.cfg.Challenger]].Challenger = true
	}
}

// Done reports whether the table has ended, an error included
// (Result.Stopped says why).
func (t *Table) Done() bool { return t.done }

// Hand is the current hand, or the last one played once it is over; nil
// before the first Advance. Number is its number, from 1. The hand is the
// table's own: read it, never play on it.
func (t *Table) Hand() (h *engine.RingHand, number int) { return t.hand, t.k }

// Seated is the entry in the chair now.
func (t *Table) Seated(chair int) Entry { return t.result().Entries[t.chair[chair]] }

// Waiting is the chair whose move the table waits for, if a Submitter's
// decision is next.
func (t *Table) Waiting() (chair int, ok bool) {
	if t.done || t.hand == nil || t.hand.Over() {
		return 0, false
	}
	c := t.hand.ToAct()
	s, ok := t.entry(c).Player.(Submitter)
	return c, ok && s.Submits()
}

// Advance plays the table forward. With no hand in progress it starts the
// next one (or ends the table: Done). Then it plays each decision whose
// player is asked, and returns at the end of the hand or at a decision
// that must come by Submit (Waiting). An error ends the table for good.
func (t *Table) Advance() error {
	if t.err != nil || t.done {
		return t.err
	}
	if t.hand == nil || t.hand.Over() {
		if err := t.between(); err != nil {
			return t.fail(err)
		}
		if t.done {
			return nil
		}
	}
	for !t.hand.Over() {
		if _, ok := t.Waiting(); ok {
			return nil
		}
		seat := t.hand.ToAct()
		p := t.entry(seat).Player
		a := p.Act(sdk.RingState(t.hand, t.k, seat, BigBlind, t.rands[seat]))
		if err := t.play(a); err != nil {
			return t.fail(fmt.Errorf("session: hand %d, seat %d (%T): %w", t.k, seat, p, err))
		}
	}
	return nil
}

// Submit plays the move waiting for chair: hand and step (the number of
// actions taken in the hand so far) name the decision it was meant for, and
// any other is refused with ErrStale. An illegal move is refused and
// changes nothing. Submit plays only that move; Advance plays on.
func (t *Table) Submit(chair, hand, step int, a sdk.Action) error {
	if t.err != nil {
		return t.err
	}
	c, ok := t.Waiting()
	if !ok || c != chair || hand != t.k || step != len(t.hand.Log) {
		return ErrStale
	}
	return t.play(a)
}

// fail ends the table with err: Done, Stopped "error", and every later
// Advance or Submit returns err.
func (t *Table) fail(err error) error {
	t.err, t.done, t.res.Stopped = err, true, StopError
	return err
}

// Result is how the table has gone so far, or went.
func (t *Table) Result() Result { return t.result() }

// between runs the table between hands: the hand cap ends it; then a
// faulted challenger; then the cutoff; then busted defenders stand up and
// are replaced, if the table replaces the busted, and then faulted ones
// (a replacement that faulted at load included); every seat with no chips
// left rebuys, every seat with more than Cap moves the excess off the
// table, and the next hand is dealt.
func (t *Table) between() error {
	k := t.k + 1
	if k > t.cfg.HandCap {
		t.done = true
		return nil
	}
	if t.cfg.EndOnOutgrowth {
		for i := range t.chair {
			if e := t.entry(i); outgrew(e.Player) {
				e.Fault = faulted(e.Player)
				t.res.Stopped, t.done = StopOutgrowth, true
				return nil
			}
		}
	}
	if t.cfg.Challenger != NoChallenger {
		if c := t.entry(t.cfg.Challenger); faulted(c.Player) != nil {
			c.Fault = faulted(c.Player)
			t.res.Stopped, t.done = StopFault, true
			return nil
		}
	}
	if k > 1 && t.cfg.Stop != nil && t.cfg.Stop(k-1) {
		t.res.Stopped, t.done = "stop", true
		return nil
	}
	t.swap()
	// The busted first, so that a replacement that faulted at load is stood
	// up by standUp's bounded check, like any other, before the deal.
	if err := t.replaceBusted(); err != nil {
		return err
	}
	if err := t.standUp(k); err != nil {
		return err
	}
	n := len(t.chair)
	t.stacks = make([]int, n)
	for i := range t.stacks { // rebuy in place, or move chips off, between hands
		e := t.entry(i)
		if e.Stack == 0 {
			e.Stack = BuyIn
			e.Bought += BuyIn
			e.Rebuys++
		}
		if e.Stack > Cap {
			e.Off += e.Stack - Cap
			e.Stack = Cap
		}
		t.stacks[i] = e.Stack
	}
	h, err := engine.NewRingHand(t.stacks, t.button, SmallBlind, BigBlind, Deck(t.cfg.Seed, k, n))
	if err != nil {
		return err
	}
	t.hand, t.k = h, k
	return nil
}

// play plays a on the current hand, and settles the hand if that ends it.
func (t *Table) play(a sdk.Action) error {
	if err := sdk.PlayRing(t.hand, a); err != nil {
		return err
	}
	if !t.hand.Over() {
		return nil
	}
	n := len(t.chair)
	rec := HandRecord{Hand: t.k, Button: t.hand.Button, Ring: t.hand, Net: make([]int, n), Stacks: make([]int, n),
		Off: make([]int, n), Seated: append([]int(nil), t.chair...)}
	for i, s := range t.hand.Seats {
		e := t.entry(i)
		rec.Stacks[i], rec.Net[i], rec.Off[i] = s.Stack, s.Stack-t.stacks[i], e.Off
		e.Stack, e.To = s.Stack, t.k
	}
	t.res.Hands = t.k
	if t.cfg.OnHand != nil {
		t.cfg.OnHand(rec)
	}
	t.button = (t.button + 1) % n
	return nil
}

func (t *Table) entry(chair int) *Entry { return &t.res.Entries[t.chair[chair]] }

// sit seats p in the chair with a buy-in, from the next hand.
func (t *Table) sit(chair int, p sdk.Bot) {
	t.enter(chair, Entry{Chair: chair, Player: p, From: t.res.Hands + 1, To: t.res.Hands, Stack: BuyIn, Bought: BuyIn},
		t.entries, nil)
	t.entries++
}

// enter puts e in the chair as the table's entry number n, its Rand from
// the "entry" stream n or, for a table resumed, the state it had (pcg).
func (t *Table) enter(chair int, e Entry, n int, pcg *rand.PCG) {
	t.res.Entries = append(t.res.Entries, e)
	t.chair[chair] = len(t.res.Entries) - 1
	if pcg == nil {
		pcg = streamPCG(t.cfg.Seed, "entry", uint64(n))
	}
	t.pcgs[chair], t.rands[chair], t.numbers[chair] = pcg, rand.New(pcg), n
}

// Swap seats p in a defender's chair from the next hand: the player there
// now plays out a hand in progress, then stands up with its chips, as one
// that faulted does (Result shows its Fault, if it had one), and p sits down
// with a buy-in. A second Swap for the chair before then replaces the
// first, and a nil p takes it back. The challenger's chair is not swapped.
func (t *Table) Swap(chair int, p sdk.Bot) error {
	if p == nil {
		delete(t.swaps, chair)
		return nil
	}
	if chair < 0 || chair >= len(t.chair) {
		return fmt.Errorf("session: no chair %d of %d to swap", chair, len(t.chair))
	}
	if chair == t.cfg.Challenger {
		return fmt.Errorf("session: chair %d is the challenger's and cannot be swapped", chair)
	}
	if t.swaps == nil {
		t.swaps = map[int]sdk.Bot{}
	}
	t.swaps[chair] = p
	return nil
}

// swap, between hands, seats the players Swap queued.
func (t *Table) swap() {
	for chair := range t.chair {
		p, ok := t.swaps[chair]
		if !ok {
			continue
		}
		t.retire(chair)
		t.sit(chair, p)
	}
	t.swaps = nil
}

// standUp, before hand k, stands up every defender that has faulted and
// seats a replacement, until each chair's bot has not faulted.
func (t *Table) standUp(k int) error {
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
			t.retire(i)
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

// retire gives the player in chair to Retire, before it stands up.
func (t *Table) retire(chair int) {
	if t.cfg.Retire != nil {
		t.cfg.Retire(t.entry(chair).Player)
	}
}

// replaceBusted, between hands, stands up each defender with no chips whose
// moves do not come by Submit and seats Replace's next bot, if the table
// replaces the busted.
func (t *Table) replaceBusted() error {
	if !t.cfg.ReplaceBusted {
		return nil
	}
	for i := range t.chair {
		e := t.entry(i)
		if i == t.cfg.Challenger || e.Stack > 0 {
			continue
		}
		if s, ok := e.Player.(Submitter); ok && s.Submits() {
			continue
		}
		t.retire(i)
		t.replaced++
		p, err := t.cfg.Replace(t.replaced)
		if err != nil {
			return fmt.Errorf("session: replacement %d: %w", t.replaced, err)
		}
		t.sit(i, p)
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

// outgrew is whether p has a memory fault.
func outgrew(p sdk.Bot) bool {
	f := faulted(p)
	return f != nil && f.Kind == arena.FaultMemory
}

// result is the table's Result. A seat that faulted in the last hand
// played has its Fault, though no hand came for it to stand up before.
func (t *Table) result() Result {
	r := t.res
	r.Entries = append([]Entry(nil), r.Entries...)
	for i := range r.Entries {
		e := &r.Entries[i]
		e.Net = e.Stack + e.Off - e.Bought
		if e.Fault == nil {
			e.Fault = faulted(e.Player)
		}
	}
	return r
}

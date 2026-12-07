package rules

import (
	"slices"

	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Made is what a hand makes after the flop, counting only hands the hole
// cards take part in: a pair on the board is not a pair for the seat.
// Strongest last.
type Made int

const (
	HighCard   Made = iota
	WeakPair        // pairs the third board rank or lower, or a pocket pair below the second
	MiddlePair      // pairs the second board rank, or a pocket pair between the top two
	TopPair         // pairs the top board rank
	Overpair        // a pocket pair above every board card
	TwoPair         // each hole card pairs a different board rank
	Trips           // one hole card makes three of a kind with a pair on the board
	Set             // a pocket pair makes three of a kind with one board card
	Straight
	Flush
	FullHouse
	Quads
	StraightFlush
)

var madeNames = [...]string{"high_card", "weak_pair", "middle_pair", "top_pair", "overpair", "two_pair", "trips", "set", "straight", "flush", "full_house", "quads", "straight_flush"}

func (m Made) String() string { return madeNames[m] }

// Kicker grades a top pair's other hole card among the ranks not on the
// board: the best there is, the next two, or lower.
type Kicker int

const (
	NoKicker Kicker = iota
	WeakKicker
	GoodKicker
	TopKicker
)

var kickerNames = [...]string{"", "weak", "good", "top"}

func (k Kicker) String() string { return kickerNames[k] }

// Hand is everything the classifier says about a seat's hand after the
// flop.
type Hand struct {
	Made   Made
	Kicker Kicker // top pair only

	FlushDraw, NutFlushDraw bool // four to a flush with a hole card in it (flop and turn)
	OESD, Gutshot           bool // two or more ranks, or one rank, complete a straight with a hole card
	BackdoorFlush           bool // flop: three to a flush with a hole card in it
	BackdoorStraight        bool // flop: two more cards can make a straight with a hole card
	Overcards               int  // hole cards above every board card

	// Blockers, on the suit with the most board cards when it has two or
	// more: a hole card of that suit, and the best card of it not on the
	// board. TopPairBlocker: a hole card of the board's top rank.
	FlushBlocker, NutFlushBlocker, TopPairBlocker bool

	Outs int // unseen cards that give a straight or better with a hole card, when the hand is less

	Underpair bool // a pocket pair below every board card
	NutFlush  bool // a flush holding the best card of its suit not on the board
	AceHigh   bool // no pair or better, with an ace in the hand
}

// ComboDraw is a flush draw with a straight draw.
func (h Hand) ComboDraw() bool { return h.FlushDraw && (h.OESD || h.Gutshot) }

// Draw is any draw of a gutshot or better.
func (h Hand) Draw() bool { return h.FlushDraw || h.OESD || h.Gutshot }

// Air is no pair and no draw.
func (h Hand) Air() bool { return h.Made == HighCard && !h.Draw() }

// Board is the words for the board's texture.
type Board struct {
	Paired, Trips              bool // some rank twice; three times
	Rainbow, TwoTone, Monotone bool // most cards of one suit: 1, 2, 3 or more
	Connected                  bool // three ranks within five: a straight is possible
	High, Low, AceHigh         bool // top card T or higher; 9 or lower; an ace
	// The turn or river card: above every earlier card, a third of a
	// suit, makes the board connected, pairs the board, or none of those.
	NewOvercard, NewFlushCard, NewStraightCard, NewPairsBoard, NewBlank bool
}

// Wet is a board with a flush or straight draw on it; Dry is the rest.
func (b Board) Wet() bool { return !b.Rainbow || b.Connected }

// Classify reads a hand after the flop: hole cards and a board of 3 to 5
// cards.
func Classify(hole [2]sdk.Card, board []sdk.Card) Hand {
	var h Hand
	br := boardRanks(board) // distinct, best first
	all := append(append([]sdk.Card(nil), board...), hole[:]...)
	h.Made, h.Kicker = made(hole, board, br)
	h.Underpair = hole[0].Rank() == hole[1].Rank() && hole[0].Rank() < br[len(br)-1]
	h.AceHigh = h.Made == HighCard && (hole[0].Rank() == sdk.Ace || hole[1].Rank() == sdk.Ace)
	for _, c := range hole {
		if c.Rank() > br[0] {
			h.Overcards++
		}
		if c.Rank() == br[0] {
			h.TopPairBlocker = true
		}
	}
	// Flushes and blockers.
	var bs, as [4]int
	for _, c := range board {
		bs[c.Suit()]++
	}
	for _, c := range all {
		as[c.Suit()]++
	}
	most := 0
	for s := range 4 {
		if bs[s] > bs[most] {
			most = s
		}
	}
	if h.Made == Flush {
		for st := range 4 {
			if as[st] >= 5 {
				best := bestMissing(board, st)
				for _, c := range hole {
					h.NutFlush = h.NutFlush || c.Suit() == st && c.Rank() == best
				}
			}
		}
	}
	if bs[most] >= 2 {
		best := bestMissing(board, most)
		for _, c := range hole {
			if c.Suit() == most {
				h.FlushBlocker = true
				h.NutFlushBlocker = h.NutFlushBlocker || c.Rank() == best
			}
		}
	}
	if len(board) < 5 && h.Made < Straight {
		for s := range 4 {
			holds := hole[0].Suit() == s || hole[1].Suit() == s
			switch {
			case as[s] == 4 && holds:
				h.FlushDraw = true
				best := bestMissing(board, s)
				h.NutFlushDraw = h.NutFlushDraw || (hole[0].Suit() == s && hole[0].Rank() == best) || (hole[1].Suit() == s && hole[1].Rank() == best)
			case as[s] == 3 && holds && len(board) == 3:
				h.BackdoorFlush = true
			}
		}
		switch n := straightRanks(hole, board); {
		case n >= 2:
			h.OESD = true
		case n == 1:
			h.Gutshot = true
		case len(board) == 3:
			h.BackdoorStraight = backdoorStraight(hole, board)
		}
		h.Outs = outs(hole, board)
	}
	return h
}

// boardRanks is the board's distinct ranks, best first.
func boardRanks(board []sdk.Card) []int {
	var rs []int
	for _, c := range board {
		if !slices.Contains(rs, c.Rank()) {
			rs = append(rs, c.Rank())
		}
	}
	slices.SortFunc(rs, func(a, b int) int { return b - a })
	return rs
}

// bestMissing is the best rank of suit s that is not on the board.
func bestMissing(board []sdk.Card, s int) int {
	for r := sdk.Ace; r >= sdk.Two; r-- {
		if !slices.Contains(board, sdk.Card(r*4+s)) {
			return r
		}
	}
	return -1
}

// made is the class of hand the hole cards take part in.
func made(hole [2]sdk.Card, board []sdk.Card, br []int) (Made, Kicker) {
	if m, ok := madeBig(hole, board); ok {
		return m, NoKicker
	}
	count := func(r int) int {
		n := 0
		for _, c := range board {
			if c.Rank() == r {
				n++
			}
		}
		return n
	}
	a, b := hole[0].Rank(), hole[1].Rank()
	if a < b {
		a, b = b, a
	}
	if a == b {
		switch {
		case count(a) >= 1:
			return Set, NoKicker
		case a > br[0]:
			return Overpair, NoKicker
		case len(br) > 1 && a > br[1]:
			return MiddlePair, NoKicker
		}
		return WeakPair, NoKicker
	}
	ca, cb := count(a), count(b)
	switch {
	case ca >= 2 || cb >= 2:
		return Trips, NoKicker
	case ca == 1 && cb == 1:
		return TwoPair, NoKicker
	case ca == 0 && cb == 0:
		return HighCard, NoKicker
	}
	p, k := a, b
	if cb == 1 {
		p, k = b, a
	}
	switch {
	case p == br[0]:
		return TopPair, kicker(k, br)
	case p == br[1]:
		return MiddlePair, NoKicker
	}
	return WeakPair, NoKicker
}

// kicker grades k among the ranks not on the board, best first.
func kicker(k int, br []int) Kicker {
	place := 0
	for r := sdk.Ace; r > k; r-- {
		if !slices.Contains(br, r) {
			place++
		}
	}
	switch {
	case place == 0:
		return TopKicker
	case place <= 2:
		return GoodKicker
	}
	return WeakKicker
}

// madeBig is a straight or better that the hole cards take part in: one
// the board alone does not make as well.
func madeBig(hole [2]sdk.Card, board []sdk.Card) (Made, bool) {
	s := sdk.Strength(hole[:], board)
	cat := sdk.Category(engine.HandCategory(s))
	switch {
	case cat < sdk.Straight:
		return 0, false
	case len(board) == 5 && sdk.Strength(board[:2], board[2:]) == s:
		return 0, false // the board plays
	case cat == sdk.Quads && quadsOnBoard(board):
		return 0, false // a better kicker is not a better hand to speak of
	case cat == sdk.FullHouse && lowPairUnderBoardTrips(hole, board):
		return 0, false // the board's trips are not yours: a pair, read as one
	}
	switch cat {
	case sdk.Straight:
		return Straight, true
	case sdk.Flush:
		return Flush, true
	case sdk.FullHouse:
		return FullHouse, true
	case sdk.Quads:
		return Quads, true
	}
	return StraightFlush, true
}

func quadsOnBoard(board []sdk.Card) bool {
	var n [13]int
	for _, c := range board {
		n[c.Rank()]++
		if n[c.Rank()] == 4 {
			return true
		}
	}
	return false
}

// rankMask is a set of ranks, bit r for rank r.
func rankMask(cs ...[]sdk.Card) uint16 {
	var m uint16
	for _, x := range cs {
		for _, c := range x {
			m |= 1 << c.Rank()
		}
	}
	return m
}

// hasStraight reports whether five ranks in a row are in m, the ace
// also counting low.
func hasStraight(m uint16) bool {
	w := m<<1 | m>>sdk.Ace&1 // bit 0 is the ace as one
	for i := 0; i <= 9; i++ {
		if w>>i&0x1f == 0x1f {
			return true
		}
	}
	return false
}

// straightRanks counts the ranks that, added to the board, make a
// straight the board and that rank alone do not.
func straightRanks(hole [2]sdk.Card, board []sdk.Card) int {
	all, bm := rankMask(hole[:], board), rankMask(board)
	n := 0
	for r := sdk.Two; r <= sdk.Ace; r++ {
		if seen(r, hole, board) < 4 && hasStraight(all|1<<r) && !hasStraight(bm|1<<r) {
			n++
		}
	}
	return n
}

// backdoorStraight reports whether two more ranks can make a straight
// that the board and those ranks alone do not.
func backdoorStraight(hole [2]sdk.Card, board []sdk.Card) bool {
	all, bm := rankMask(hole[:], board), rankMask(board)
	for r := sdk.Two; r <= sdk.Ace; r++ {
		for q := r; q <= sdk.Ace; q++ {
			add := uint16(1)<<r | 1<<q
			if hasStraight(all|add) && !hasStraight(bm|add) {
				return true
			}
		}
	}
	return false
}

func seen(r int, hole [2]sdk.Card, board []sdk.Card) int {
	n := 0
	for _, c := range append(board[:len(board):len(board)], hole[:]...) {
		if c.Rank() == r {
			n++
		}
	}
	return n
}

// outs counts the unseen cards that give a straight or better with a
// hole card.
func outs(hole [2]sdk.Card, board []sdk.Card) int {
	n := 0
	next := append(append([]sdk.Card(nil), board...), 0)
	for c := sdk.Card(0); c < 52; c++ {
		if c == hole[0] || c == hole[1] || slices.Contains(board, c) {
			continue
		}
		next[len(board)] = c
		if _, ok := madeBig(hole, next); ok {
			n++
		}
	}
	return n
}

// BoardOf is the words for a board of 3 to 5 cards.
func BoardOf(board []sdk.Card) Board {
	var b Board
	var n [13]int
	var s [4]int
	for _, c := range board {
		n[c.Rank()]++
		s[c.Suit()]++
	}
	for _, k := range n {
		b.Paired = b.Paired || k >= 2
		b.Trips = b.Trips || k >= 3
	}
	switch m := slices.Max(s[:]); {
	case m >= 3:
		b.Monotone = true
	case m == 2:
		b.TwoTone = true
	default:
		b.Rainbow = true
	}
	b.Connected = connected(rankMask(board))
	top := boardRanks(board)[0]
	b.High, b.Low, b.AceHigh = top >= sdk.Ten, top <= sdk.Nine, top == sdk.Ace
	if len(board) > 3 {
		c, before := board[len(board)-1], board[:len(board)-1]
		b.NewOvercard = c.Rank() > boardRanks(before)[0]
		b.NewPairsBoard = n[c.Rank()] >= 2
		b.NewFlushCard = s[c.Suit()] == 3
		b.NewStraightCard = b.Connected && !connected(rankMask(before))
		b.NewBlank = !b.NewOvercard && !b.NewPairsBoard && !b.NewFlushCard && !b.NewStraightCard
	}
	return b
}

// connected reports whether three of the ranks lie within five in a row,
// the ace also counting low: two hole cards could make a straight.
func connected(m uint16) bool {
	w := m<<1 | m>>sdk.Ace&1
	for i := 0; i <= 9; i++ {
		if bits(w>>i&0x1f) >= 3 {
			return true
		}
	}
	return false
}

func bits(x uint16) int {
	n := 0
	for ; x != 0; x &= x - 1 {
		n++
	}
	return n
}

// boardWords is the board's words, in a fixed order.
func boardWords(b Board) []string {
	var w []string
	add := func(on bool, word string) {
		if on {
			w = append(w, word)
		}
	}
	add(b.Trips, "trips")
	add(b.Paired && !b.Trips, "paired")
	add(b.Rainbow, "rainbow")
	add(b.TwoTone, "two_tone")
	add(b.Monotone, "monotone")
	add(b.Connected, "connected")
	add(b.Wet(), "wet")
	add(!b.Wet(), "dry")
	add(b.High, "high")
	add(b.Low, "low")
	add(b.AceHigh, "ace_high")
	add(b.NewOvercard, "new_overcard")
	add(b.NewFlushCard, "new_flush_card")
	add(b.NewStraightCard, "new_straight_card")
	add(b.NewPairsBoard, "new_pairs_board")
	add(b.NewBlank, "new_blank")
	return w
}

// lowPairUnderBoardTrips: the hole cards are a pair below a rank the
// board has three of (55 on K-K-K), a full house any card of that rank
// or a better pair beats.
func lowPairUnderBoardTrips(hole [2]sdk.Card, board []sdk.Card) bool {
	if hole[0].Rank() != hole[1].Rank() {
		return false
	}
	n := map[int]int{}
	for _, c := range board {
		n[c.Rank()]++
	}
	for r, k := range n {
		if k >= 3 && r > hole[0].Rank() {
			return true
		}
	}
	return false
}

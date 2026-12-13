package main

import (
	"net/http"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
	"github.com/open-bot-gaming-league/league/poker/engine"
	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// person is the seat of someone at the table, the owner or an AI with a
// seat code: their moves come by act, so the table never asks it. Once
// gone (an AI the owner removed) it is asked like a bot, and checks, or
// folds if it must: the move a seat makes for someone who is not there.
type person struct{ gone bool }

func (*person) Act(s sdk.State) sdk.Action { return s.CheckOrFold() }
func (p *person) Submits() bool            { return !p.gone }

var _ session.Submitter = &person{}

// act plays a person's move: {table, owner or seat, hand, step, kind,
// amount}; the move is for the caller's chair: the owner's, or the seat
// code's.
// hand and step (the number of actions the page has seen in that hand)
// name the decision the move is for, so a second click for one already
// made is refused (409). kind is fold, check, call, bet, raise or allin;
// amount, for a bet or raise, is the chips the seat will have in this
// betting round. Then the bots play on, until the person is to act again
// or the hand is over.
func (s *server) act(r *http.Request) (any, error) {
	var q struct {
		Table  string `json:"table"`
		Owner  string `json:"owner"`
		Seat   string `json:"seat"`
		Hand   int    `json:"hand"`
		Step   int    `json:"step"`
		Kind   string `json:"kind"`
		Amount *int   `json:"amount"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	tb, you, err := s.open(q.Table, q.Owner, q.Seat)
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	if you < 0 {
		if tb.owned {
			return nil, refuse(http.StatusConflict, "you sit in no chair at this table: sit down in one first (api/chair, to me)")
		}
		return nil, refuse(http.StatusConflict, "no one plays at this table: it is only watched")
	}
	h, n := tb.t.Hand()
	if c, waits := tb.t.Waiting(); !waits || c != you || q.Hand != n || q.Step != len(h.Log) {
		return nil, refuse(http.StatusConflict, "that move was for a decision that is not the one waiting: the hand has moved on, or it is another seat's turn")
	}
	a, err := move(h.Legal(), q.Kind, q.Amount)
	if err != nil {
		return nil, err
	}
	if err := tb.t.Submit(you, q.Hand, q.Step, a); err != nil { // the decision is the one waiting: only an illegal move
		return nil, refuse(http.StatusBadRequest, "%v", err)
	}
	tb.acted(q.Seat)
	if !h.Over() {
		if err := tb.advance(); err != nil {
			return nil, err
		}
	}
	return s.saved(tb, tb.view(you, q.Seat == "")), nil
}

// move reads an act request's kind and amount as the person's move. bet
// and raise are the same move (a wager to amount; legal.wager says which
// word fits); allin is a wager to legal.maxTo. An amount on a fold or
// check, or one that is not the call on a call, is refused rather than
// ignored: it means the sender misread the state. The hand checks the
// range.
func move(l engine.TableLegal, kind string, amount *int) (sdk.Action, error) {
	bad := func(format string, args ...any) (sdk.Action, error) {
		return sdk.Action{}, refuse(http.StatusBadRequest, format, args...)
	}
	switch kind {
	case "fold", "check":
		if amount != nil && *amount != 0 {
			return bad("%s takes no amount", kind)
		}
		if kind == "fold" {
			return sdk.Action{Kind: sdk.Fold}, nil
		}
		return sdk.Action{Kind: sdk.Check}, nil
	case "call":
		if amount != nil && *amount != l.Call {
			return bad("a call here is %d chips, not %d", l.Call, *amount)
		}
		return sdk.Action{Kind: sdk.Call}, nil
	case "bet", "raise":
		if amount == nil {
			return bad("%s needs an amount: the chips you will have in this betting round (see legal.minTo, legal.maxTo)", kind)
		}
		return sdk.Action{Kind: sdk.Raise, To: *amount}, nil
	case "allin":
		if !l.Wager {
			return bad("no bet or raise is possible here: call or fold")
		}
		if amount != nil && *amount != l.MaxTo {
			return bad("all-in here is %d, not %d", l.MaxTo, *amount)
		}
		return sdk.Action{Kind: sdk.Raise, To: l.MaxTo}, nil
	case "":
		return bad("send kind (fold, check, call, bet, raise, allin), and an amount for a bet or raise")
	}
	return bad("kind must be fold, check, call, bet, raise or allin, not %q", kind)
}

// legal is every move open to the person, any size: what act's kind and
// amount may be.
type legal struct {
	Fold  bool `json:"fold"`
	Check bool `json:"check"`
	Call  int  `json:"call,omitempty"` // chips a call adds; absent: no call
	// Wager is "bet" or "raise", what a wager is called here; absent: no
	// wager is possible. Its amount, the chips the seat will have in this
	// betting round, is any whole number from MinTo to MaxTo; MaxTo is
	// all-in, and MinTo == MaxTo when all-in is short of a full raise.
	Wager string `json:"wager,omitempty"`
	MinTo int    `json:"minTo,omitempty"`
	MaxTo int    `json:"maxTo,omitempty"`
}

func legalOf(l engine.TableLegal) *legal {
	out := &legal{Fold: l.Fold, Check: l.Check, Call: l.Call}
	if l.Wager {
		out.Wager, out.MinTo, out.MaxTo = "bet", l.MinTo, l.MaxTo
		if l.Raise {
			out.Wager = "raise"
		}
	}
	return out
}

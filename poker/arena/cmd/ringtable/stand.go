package main

import "net/http"

// stand stands the owner up from their chair: {table, owner}. A bot from
// the pool sits down there at the next hand, as one does in a chair taken
// back from an AI; a move the table waits for from the owner now is
// checked, or folded, for them, and the table plays on. The owner keeps
// the table: they watch it (their seat's cards no longer show once the bot
// sits down), deal its hands and give its chairs to AIs. Standing up again
// is refused (409).
func (s *server) stand(r *http.Request) (any, error) {
	var q struct {
		Table string `json:"table"`
		Owner string `json:"owner"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.Owner == "" {
		return nil, refuse(http.StatusBadRequest, "only the table's owner can stand up from it")
	}
	tb, you, err := s.open(q.Table, q.Owner, "")
	if err != nil {
		return nil, err
	}
	defer tb.mu.Unlock()
	switch {
	case you < 0:
		return nil, refuse(http.StatusConflict, "no one plays at this table: it is only watched")
	case tb.t.Done():
		return nil, refuse(http.StatusConflict, "the table has ended")
	case tb.stood:
		return nil, refuse(http.StatusConflict, "you have already stood up from this table")
	}
	// The bot is queued before the owner is marked gone: if it can't start,
	// the owner still sits and may try again.
	if err := tb.fromPool(tb.you); err != nil {
		return nil, err
	}
	tb.stood = true
	tb.me.Bot.(*person).gone = true
	if h, _ := tb.t.Hand(); h != nil && !h.Over() {
		if err := tb.advance(); err != nil {
			return nil, err
		}
	}
	return tb.view(you), nil
}

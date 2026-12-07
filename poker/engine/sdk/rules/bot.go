package rules

import (
	"fmt"
	"os"
	"strings"

	"github.com/open-bot-gaming-league/league/poker/engine/sdk"
)

// Bot plays by a rule book: an sdk.Bot.
type Bot struct {
	Book  *Book
	Stats *Stats
	// OnDecision, when set, is shown every decision (Decision.String is
	// its trace).
	OnDecision func(*Decision)

	counts map[string]*Fired
}

// Fired is how often a rule took part in decisions, and how often the
// move played came from it (a base or override whose play held the
// drawn leaf, a modifier that multiplied the drawn action).
type Fired struct {
	Rule          string
	Kind          Kind
	Matched, Drew int
}

// New is a bot playing book.
func New(book *Book) *Bot {
	return &Bot{Book: book, Stats: NewStats(), counts: map[string]*Fired{}}
}

// Load parses a rule file and makes a bot of it.
func Load(path string) (*Bot, error) {
	src, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	b, err := Parse(path, src)
	if err != nil {
		return nil, err
	}
	return New(b), nil
}

// Act plays one decision.
func (bot *Bot) Act(s sdk.State) sdk.Action {
	bot.Stats.See(s)
	d := bot.Book.Decide(NewSpot(s, bot.Book, bot.Stats))
	bot.Stats.Acted(d.Action)
	drawn := d.Chosen
	drawnAction := strings.Fields(drawn)[0]
	for _, c := range d.Parts {
		f := bot.counts[c.Rule.Name]
		if f == nil {
			f = &Fired{Rule: c.Rule.Name, Kind: c.Rule.Kind}
			bot.counts[c.Rule.Name] = f
		}
		f.Matched++
		switch c.Rule.Kind {
		case Modifier:
			if _, ok := c.Rule.Adjust[drawnAction]; ok {
				f.Drew++
			}
		default:
			for _, r := range c.Rule.Play {
				if r.Leaf() == drawn && r.Share > 0 {
					f.Drew++
					break
				}
			}
		}
	}
	if bot.OnDecision != nil {
		bot.OnDecision(d)
	}
	return d.Action
}

// Counts is every rule's counts, in file order; rules that never took
// part have zeros.
func (bot *Bot) Counts() []Fired {
	out := make([]Fired, 0, len(bot.Book.Rules))
	for _, r := range bot.Book.Rules {
		if f := bot.counts[r.Name]; f != nil {
			out = append(out, *f)
		} else {
			out = append(out, Fired{Rule: r.Name, Kind: r.Kind})
		}
	}
	return out
}

// CountsText is the counts as a table, one rule per line.
func (bot *Bot) CountsText() string {
	var b strings.Builder
	fmt.Fprintf(&b, "%-8s %7s %7s  %s\n", "kind", "matched", "drew", "rule")
	for _, f := range bot.Counts() {
		fmt.Fprintf(&b, "%-8v %7d %7d  %s\n", f.Kind, f.Matched, f.Drew, f.Rule)
	}
	return b.String()
}

package search

// The league's fuel rule for a six-seat table's seat, which the bot
// cannot ask for and so assumes (poker/arena: Limits; session: Limits): a
// bank that starts at Ceiling and gains PerDecision at every decision, of
// which one decision may spend at most Ceiling. A bot that spends more
// than its share runs out of fuel and stops playing, so the bot keeps the
// same bank itself and plans each decision to stay inside it. The plan is
// a target, checked every few iterations, with margins (overhead, keep)
// measured in the league's sandbox; a host with a different rule or a
// slower clock check would need them measured again.
const (
	LeaguePerDecision = 100_000_000
	LeagueCeiling     = 1_000_000_000
)

// Fuel is the fuel rule the bot keeps to.
type Fuel struct {
	PerDecision, Ceiling int64
}

// overhead is fuel a decision spends outside the bot's own clock: the
// state read and the move written, with room to spare (measured at about
// 25,000 in the league's sandbox).
const overhead = 200_000

// keep is the share of what a decision may spend that the bot plans to
// use: the search checks its clock every few iterations, so it can run a
// little past its plan.
const keep = 0.9

// bank tracks the fuel the bot holds, by the rule in Fuel.
type bank struct {
	rule Fuel
	held int64
}

func newBank(rule Fuel) *bank { return &bank{rule: rule, held: rule.Ceiling} }

// allow starts a decision and returns the most it may spend: want, if
// the bank holds it, never more than the decision's share.
func (b *bank) allow(want int64) int64 {
	b.held += b.rule.PerDecision
	most := int64(keep*float64(min(b.held, b.rule.Ceiling))) - overhead
	return max(0, min(want, most))
}

// spent ends a decision that used used fuel by the bot's clock.
func (b *bank) spent(used int64) { b.held -= min(b.held, used+overhead) }

// want is the fuel the bot would like for a decision with potBB big
// blinds in the pot: little for a pot no one has raised, more as the pot
// grows, up to ten decisions' worth. allow holds it to what the bank
// holds. Where pots stay small it asks for less than the rule gives, so
// the bank grows and the surplus is never spent (only a decision is
// capped, not the bank), which keeps the bot frugal there.
func (b *bank) want(potBB float64) int64 {
	w := min(max(potBB/6, 0.3), 10)
	return int64(w * float64(b.rule.PerDecision))
}

// League is the configuration the bot plays the league with.
func League() Config {
	return Config{Fuel: Fuel{PerDecision: LeaguePerDecision, Ceiling: LeagueCeiling}, CardAware: true}
}

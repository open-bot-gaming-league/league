package rules

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"math"
	"slices"
	"sort"
	"strconv"
	"strings"

	"go.yaml.in/yaml/v3"
)

// Book is a parsed rule file.
type Book struct {
	Rules  []*Rule
	Labels map[string]*Label
	// EquitySamples is how many deals Equity plays out after the flop
	// (settings: equity_samples; default 1000).
	EquitySamples int
}

func (b *Book) equitySamples() int {
	if b == nil || b.EquitySamples < 1 {
		return 1000
	}
	return b.EquitySamples
}

// Kind is how a rule's play combines with the others.
type Kind int

const (
	// Base plays merge with the other matching bases, by weight.
	Base Kind = iota
	// A Modifier multiplies the merged play's actions and sizes.
	Modifier
	// An Override's play replaces the bases and modifiers.
	Override
)

var kindNames = [...]string{"base", "modifier", "override"}

func (k Kind) String() string { return kindNames[k] }

// Rule is one rule of a book.
type Rule struct {
	Name   string
	Kind   Kind
	When   []Cond
	Play   []Row              // base and override
	Adjust map[string]float64 // modifier: action (fold, check, call, raise, allin) or "size" -> factor
	Weight float64
	Note   string
	Line   int // where the rule starts in the file
}

// Label is a coach's word for a kind of opponent: every stat condition
// must hold.
type Label struct {
	Name  string
	Stats []statCond
}

// Row is one row of a play: an action, maybe a size, maybe a share.
type Row struct {
	Action string  // fold, check, call, raise, allin
	Size   Size    // raise only
	Share  float64 // of the play, 0 to 1, after rows without a share are given what is left
	Text   string  // as written
}

// Leaf names the row's action and size: rows with the same leaf merge.
func (r Row) Leaf() string {
	if r.Action == "raise" && !r.Size.none() {
		return "raise " + r.Size.Text
	}
	return r.Action
}

// Size is a bet or raise size.
type Size struct {
	BB, X, Pot float64 // to BB big blinds; to X times the bet faced; by Pot times the pot after calling
	PerLimper  float64 // big blinds added per limper
	PerCaller  float64 // big blinds added per caller of the bet faced
	PerCallerX float64 // times the bet faced, added per caller
	PlusBB     float64 // big blinds added (or, below 0, taken away) once
	Min        bool    // the smallest legal raise
	Text       string
}

func (z Size) none() bool { return z.Text == "" }

// Cond is one condition of a rule's when.
type Cond struct {
	Key, Text string // as written: "position", "[UTG, HJ]"
	match     func(*Spot) bool
}

// Match reports whether the condition holds in sp.
func (c Cond) Match(sp *Spot) bool { return c.match(sp) }

// ParseError is every problem found in a rule file, each with its line.
type ParseError struct {
	File     string
	Problems []Problem
}

// Problem is one mistake in a rule file.
type Problem struct {
	Line, Col int
	Rule      string // the rule's name, if known
	Msg       string
}

func (e *ParseError) Error() string {
	var b strings.Builder
	for i, p := range e.Problems {
		if i > 0 {
			b.WriteByte('\n')
		}
		fmt.Fprintf(&b, "%s:%d:%d: ", e.File, p.Line, p.Col)
		if p.Rule != "" {
			fmt.Fprintf(&b, "rule %q: ", p.Rule)
		}
		b.WriteString(p.Msg)
	}
	return b.String()
}

type parser struct {
	file     string
	problems []Problem
	rule     string
	labels   map[string]*Label
}

func (p *parser) fail(n *yaml.Node, format string, args ...any) {
	p.problems = append(p.problems, Problem{Line: n.Line, Col: n.Column, Rule: p.rule, Msg: fmt.Sprintf(format, args...)})
}

// Parse reads a rule file. file names it in error messages. The error,
// when there is one, is a *ParseError listing every problem found.
func Parse(file string, src []byte) (*Book, error) {
	notYAML := func(err error) error {
		return &ParseError{File: file, Problems: []Problem{{Line: yamlLine(err), Col: 1, Msg: "not YAML: " + yamlMsg(err) + " (YAML names the line where the block starts; look for a misaligned line below it)"}}}
	}
	var doc yaml.Node
	dec := yaml.NewDecoder(bytes.NewReader(src))
	err := dec.Decode(&doc)
	if errors.Is(err, io.EOF) || err == nil && len(doc.Content) == 0 {
		return nil, &ParseError{File: file, Problems: []Problem{{Line: 1, Col: 1, Msg: "the file is empty: it needs a rules: list"}}}
	}
	if err != nil {
		return nil, notYAML(err)
	}
	p := &parser{file: file, labels: map[string]*Label{}}
	b := &Book{Labels: p.labels}
	// A rule file is one document: a second one (after ---) would be
	// ignored, and with it whatever rules it holds.
	var more yaml.Node
	switch err := dec.Decode(&more); {
	case errors.Is(err, io.EOF):
	case err != nil:
		return nil, notYAML(err)
	default:
		p.fail(&more, "a second YAML document (after ---): a rule file is one document, so its rules would be lost; remove the ---")
	}
	p.duplicateKeys(&doc)
	top := doc.Content[0]
	if top.Kind != yaml.MappingNode {
		p.fail(top, "the file must be a mapping with rules: (and labels:, settings: if wanted)")
		return nil, p.err()
	}
	// Labels first: rules may name them wherever they sit in the file.
	var rulesNode *yaml.Node
	for i := 0; i < len(top.Content); i += 2 {
		k, v := top.Content[i], top.Content[i+1]
		switch k.Value {
		case "rules":
			rulesNode = v
		case "labels":
			p.parseLabels(v)
		case "settings":
			p.parseSettings(v, b)
		default:
			p.fail(k, "unknown section %q%s; the sections are rules, labels and settings", k.Value, suggest(k.Value, []string{"rules", "labels", "settings"}))
		}
	}
	if rulesNode == nil {
		p.fail(top, "no rules: section")
		return nil, p.err()
	}
	if rulesNode.Kind != yaml.SequenceNode {
		p.fail(rulesNode, "rules: must be a list, each item starting with \"- name:\"")
		return nil, p.err()
	}
	names := map[string]int{}
	for _, n := range rulesNode.Content {
		r := p.parseRule(n)
		if r == nil {
			continue
		}
		if line, dup := names[r.Name]; dup {
			p.fail(n, "a second rule named %q (the first is on line %d); names must differ, the trace and counts go by name", r.Name, line)
		}
		names[r.Name] = r.Line
		b.Rules = append(b.Rules, r)
	}
	p.rule = ""
	if err := p.err(); err != nil {
		return nil, err
	}
	return b, nil
}

// duplicateKeys reports a key given twice in one mapping, anywhere in
// the file: YAML keeps the last and drops the first without a word (a
// second rules: list would replace the first).
func (p *parser) duplicateKeys(n *yaml.Node) {
	if n.Kind == yaml.MappingNode {
		first := map[string]int{}
		for i := 0; i+1 < len(n.Content); i += 2 {
			k := n.Content[i]
			if line, dup := first[k.Value]; dup {
				p.fail(k, "%q is given twice here (first on line %d); YAML would keep only this one and drop the first", k.Value, line)
				continue
			}
			first[k.Value] = k.Line
		}
	}
	for _, c := range n.Content {
		p.duplicateKeys(c)
	}
}

func (p *parser) err() error {
	if len(p.problems) == 0 {
		return nil
	}
	return &ParseError{File: p.file, Problems: p.problems}
}

func (p *parser) parseSettings(n *yaml.Node, b *Book) {
	if n.Kind != yaml.MappingNode {
		p.fail(n, "settings: must be a mapping")
		return
	}
	for i := 0; i < len(n.Content); i += 2 {
		k, v := n.Content[i], n.Content[i+1]
		switch k.Value {
		case "equity_samples":
			x, err := strconv.Atoi(v.Value)
			if err != nil || x < 1 || x > 100000 {
				p.fail(v, "equity_samples is a whole number from 1 to 100000 (a few hundred is plenty), not %q", v.Value)
				continue
			}
			b.EquitySamples = x
		default:
			p.fail(k, "unknown setting %q; the one setting is equity_samples", k.Value)
		}
	}
}

func (p *parser) parseLabels(n *yaml.Node) {
	if n.Kind != yaml.MappingNode {
		p.fail(n, "labels: must be a mapping of names to stat conditions, like  nit: {vpip: \"< 15%% min 50\"}")
		return
	}
	for i := 0; i < len(n.Content); i += 2 {
		k, v := n.Content[i], n.Content[i+1]
		if !isName(k.Value) || reservedVillainWord[k.Value] {
			p.fail(k, "label %q: a label is one word of letters, digits and _, and not any or none", k.Value)
			continue
		}
		if v.Kind != yaml.MappingNode || len(v.Content) == 0 {
			p.fail(v, "label %q: give its stats, like  {vpip: \"> 40%% min 30\"}", k.Value)
			continue
		}
		l := &Label{Name: k.Value}
		for j := 0; j < len(v.Content); j += 2 {
			if sc, ok := p.parseStat(v.Content[j], v.Content[j+1], v.Content[j].Value); ok {
				l.Stats = append(l.Stats, sc)
			}
		}
		p.labels[k.Value] = l
	}
}

var reservedVillainWord = map[string]bool{"any": true, "none": true}

func isName(s string) bool {
	if s == "" {
		return false
	}
	for _, c := range s {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '_') {
			return false
		}
	}
	return true
}

var ruleKeys = []string{"name", "kind", "when", "play", "adjust", "weight", "note"}

func (p *parser) parseRule(n *yaml.Node) *Rule {
	p.rule = ""
	if n.Kind != yaml.MappingNode {
		p.fail(n, "each rule is a mapping with name:, when:, and play: (or adjust: for a modifier)")
		return nil
	}
	r := &Rule{Line: n.Line, Weight: math.NaN()}
	fields := map[string]*yaml.Node{}
	for i := 0; i < len(n.Content); i += 2 {
		k := n.Content[i]
		if !slices.Contains(ruleKeys, k.Value) {
			p.fail(k, "unknown key %q%s; a rule has %s", k.Value, suggest(k.Value, ruleKeys), strings.Join(ruleKeys, ", "))
			continue
		}
		fields[k.Value] = n.Content[i+1]
	}
	if v := fields["name"]; v == nil || strings.TrimSpace(v.Value) == "" {
		p.fail(n, "a rule needs a name:")
		return nil
	}
	r.Name = strings.TrimSpace(fields["name"].Value)
	p.rule = r.Name
	if v := fields["note"]; v != nil {
		r.Note = v.Value
	}
	if v := fields["kind"]; v != nil {
		switch v.Value {
		case "base":
		case "modifier":
			r.Kind = Modifier
		case "override":
			r.Kind = Override
		default:
			p.fail(v, "kind %q%s: it is base (the default), modifier or override", v.Value, suggest(v.Value, kindNames[:]))
		}
	}
	if v := fields["when"]; v != nil {
		r.When = p.parseWhen(v)
	}
	switch r.Kind {
	case Modifier:
		if v := fields["play"]; v != nil {
			p.fail(v, "a modifier has adjust:, not play: (it multiplies the merged play; a rule with its own play is a base or an override)")
		}
		if v := fields["adjust"]; v == nil {
			p.fail(n, "a modifier needs adjust:, like  adjust: {raise: x1.5, fold: x0.5}")
		} else {
			r.Adjust = p.parseAdjust(v)
		}
	default:
		if v := fields["adjust"]; v != nil {
			p.fail(v, "adjust: is for modifiers; add  kind: modifier  or write a play:")
		}
		if v := fields["play"]; v == nil {
			p.fail(n, "a %v rule needs play:, like  play: [raise 2.5bb 70%%, call]", r.Kind)
		} else {
			r.Play = p.parsePlay(v)
		}
	}
	if v := fields["weight"]; v != nil {
		w, err := strconv.ParseFloat(v.Value, 64)
		if err != nil || !(w > 0) || math.IsInf(w, 0) {
			p.fail(v, "weight is a number above 0, not %q", v.Value)
		} else {
			r.Weight = w
		}
	}
	if math.IsNaN(r.Weight) {
		r.Weight = float64(max(len(r.When), 1)) // specificity
	}
	return r
}

// parsePlay reads a play: one row as a string, or a list of rows.
func (p *parser) parsePlay(n *yaml.Node) []Row {
	var nodes []*yaml.Node
	switch n.Kind {
	case yaml.ScalarNode:
		nodes = []*yaml.Node{n}
	case yaml.SequenceNode:
		nodes = n.Content
	default:
		p.fail(n, "play: is a row (\"raise 2.5bb\") or a list of rows ([call 60%%, raise 3x 40%%])")
		return nil
	}
	if len(nodes) == 0 {
		p.fail(n, "play: is empty")
		return nil
	}
	var rows []Row
	given, open := 0.0, 0
	seen := map[string]bool{}
	for _, x := range nodes {
		if x.Kind != yaml.ScalarNode {
			p.fail(x, "a row is one line of text, like \"raise 3x 40%%\"")
			continue
		}
		row, err := parseRow(x.Value)
		if err != nil {
			p.fail(x, "%v", err)
			continue
		}
		if seen[row.Leaf()] {
			p.fail(x, "%q twice in one play; give it one row", row.Leaf())
		}
		seen[row.Leaf()] = true
		if math.IsNaN(row.Share) {
			open++
		} else {
			given += row.Share
		}
		rows = append(rows, row)
	}
	switch {
	case given > 1+1e-9:
		p.fail(n, "the rows' shares add to %s; at most 100%%", pct(given))
	case open == 0 && given < 1-1e-9 && len(rows) == len(nodes):
		p.fail(n, "the rows' shares add to %s; make them 100%%, or leave one row without a share to take the rest", pct(given))
	}
	for i := range rows {
		if math.IsNaN(rows[i].Share) {
			rows[i].Share = (1 - given) / float64(open)
		}
	}
	return rows
}

func pct(x float64) string { return strconv.FormatFloat(math.Round(x*1e4)/100, 'f', -1, 64) + "%" }

var actionWords = []string{"fold", "check", "call", "raise", "bet", "allin"}

// parseRow reads "raise 2.5bb 70%", "bet 1/3 pot", "call", "raise 3bb +1bb/limper 50%", "bet pot +1bb".
func parseRow(s string) (Row, error) {
	row := Row{Share: math.NaN(), Text: strings.TrimSpace(s)}
	f := strings.Fields(strings.ToLower(s))
	if len(f) == 0 {
		return row, fmt.Errorf("an empty row")
	}
	a := f[0]
	switch a {
	case "bet":
		a = "raise"
	case "all-in", "shove", "jam":
		a = "allin"
	}
	if !slices.Contains(actionWords, a) {
		return row, fmt.Errorf("row %q: %q is not an action%s; actions are fold, check, call, bet or raise (the same move), allin", s, f[0], suggest(f[0], actionWords))
	}
	row.Action = a
	f = f[1:]
	// A last word "N%" is the row's share, unless "pot" follows it.
	if n := len(f); n > 0 && strings.HasSuffix(f[n-1], "%") {
		x, err := strconv.ParseFloat(strings.TrimSuffix(f[n-1], "%"), 64)
		if err != nil || x < 0 || x > 100 {
			return row, fmt.Errorf("row %q: %q is not a share from 0%% to 100%%", s, f[n-1])
		}
		row.Share = x / 100
		f = f[:n-1]
	}
	if len(f) > 0 && a != "raise" {
		return row, fmt.Errorf("row %q: only bet or raise takes a size; %s does not", s, a)
	}
	if len(f) == 0 && a == "raise" {
		why := ""
		if !math.IsNaN(row.Share) {
			why = fmt.Sprintf(" (%s here is the row's share; a bet of that much of the pot is \"%s pot\")", pct(row.Share), pct(row.Share))
		}
		return row, fmt.Errorf("row %q: %s needs a size: 2.5bb, 3x, 60%% pot, pot or min%s", s, f0(s), why)
	}
	if len(f) > 0 {
		z, err := parseSize(f)
		if err != nil {
			return row, fmt.Errorf("row %q: %v", s, err)
		}
		row.Size = z
	}
	return row, nil
}

// parseSize reads the size words of a row.
func parseSize(f []string) (Size, error) {
	z := Size{Text: strings.Join(f, " ")}
	base := false
	for i := 0; i < len(f); i++ {
		w := f[i]
		switch {
		case (strings.HasPrefix(w, "+") || strings.HasPrefix(w, "-")) && !strings.Contains(w, "/"):
			if !strings.HasSuffix(w, "bb") {
				return z, fmt.Errorf("%q: a flat addition is in big blinds, like +1bb or -1bb", w)
			}
			x, err := num(strings.TrimSuffix(w[1:], "bb"))
			if err != nil {
				return z, err
			}
			if w[0] == '-' {
				x = -x
			}
			z.PlusBB += x
			if !base {
				return z, fmt.Errorf("%q: an addition needs a size before it, like pot +1bb", z.Text)
			}
			continue
		case strings.HasPrefix(w, "+"):
			amount, per, _ := strings.Cut(w[1:], "/")
			switch {
			case strings.HasSuffix(amount, "bb") && per == "limper":
				x, err := num(strings.TrimSuffix(amount, "bb"))
				if err != nil {
					return z, err
				}
				z.PerLimper = x
			case strings.HasSuffix(amount, "bb") && per == "caller":
				x, err := num(strings.TrimSuffix(amount, "bb"))
				if err != nil {
					return z, err
				}
				z.PerCaller = x
			case strings.HasSuffix(amount, "x") && per == "caller":
				x, err := num(strings.TrimSuffix(amount, "x"))
				if err != nil {
					return z, err
				}
				z.PerCallerX = x
			default:
				return z, fmt.Errorf("%q: additions are +Nbb/limper, +Nbb/caller, +Nx/caller, or +Nbb / -Nbb once", w)
			}
			continue
		case base:
			return z, fmt.Errorf("%q: one size per row (then +Nbb/limper, +Nbb/caller, +Nx/caller, +Nbb or -Nbb)", strings.Join(f, " "))
		}
		base = true
		switch {
		case w == "pot":
			z.Pot = 1
		case w == "min":
			z.Min = true
		case strings.HasSuffix(w, "bb"):
			x, err := num(strings.TrimSuffix(w, "bb"))
			if err != nil {
				return z, err
			}
			z.BB = x
		case strings.HasSuffix(w, "x"):
			x, err := num(strings.TrimSuffix(w, "x"))
			if err != nil {
				return z, err
			}
			z.X = x
		case i+1 < len(f) && f[i+1] == "pot":
			x, err := potShare(w)
			if err != nil {
				return z, err
			}
			z.Pot = x
			i++
		default:
			return z, fmt.Errorf("%q is not a size; sizes are 2.5bb (to, in big blinds), 3x (times the bet faced), 60%% pot, 1/3 pot, pot, min", w)
		}
	}
	if !base {
		return z, fmt.Errorf("%q: an addition needs a size before it, like 3bb +1bb/limper", z.Text)
	}
	return z, nil
}

func potShare(w string) (float64, error) {
	if a, b, ok := strings.Cut(w, "/"); ok {
		x, err1 := num(a)
		y, err2 := num(b)
		if err1 != nil || err2 != nil || y == 0 {
			return 0, fmt.Errorf("%q is not a fraction of the pot", w)
		}
		return x / y, nil
	}
	if strings.HasSuffix(w, "%") {
		x, err := num(strings.TrimSuffix(w, "%"))
		return x / 100, err
	}
	return num(w)
}

func num(s string) (float64, error) {
	x, err := strconv.ParseFloat(s, 64)
	if err != nil || x < 0 || math.IsInf(x, 0) || math.IsNaN(x) {
		return 0, fmt.Errorf("%q is not a number", s)
	}
	return x, nil
}

// parseAdjust reads a modifier's factors: {raise: x1.5, fold: 0.5, size: x1.2}.
func (p *parser) parseAdjust(n *yaml.Node) map[string]float64 {
	if n.Kind != yaml.MappingNode || len(n.Content) == 0 {
		p.fail(n, "adjust: maps actions (or size) to factors, like {raise: x1.5, fold: x0.5}")
		return nil
	}
	out := map[string]float64{}
	keys := append(slices.Clone(actionWords), "size")
	for i := 0; i < len(n.Content); i += 2 {
		k, v := n.Content[i], n.Content[i+1]
		key := k.Value
		if key == "bet" {
			key = "raise"
		}
		if !slices.Contains(keys, key) {
			p.fail(k, "adjust %q%s: adjust names an action (fold, check, call, bet or raise, allin) or size", k.Value, suggest(k.Value, keys))
			continue
		}
		x, err := num(strings.TrimPrefix(strings.ToLower(v.Value), "x"))
		if err != nil || key == "size" && x == 0 {
			p.fail(v, "adjust %s: %q is not a factor; write x1.5, x0.5 or x0 (size: above 0)", k.Value, v.Value)
			continue
		}
		out[key] = x
	}
	return out
}

// suggest is ` (did you mean "x"?)` when s is close to one of words.
func suggest(s string, words []string) string {
	best, bestD := "", 3
	for _, w := range words {
		if d := distance(strings.ToLower(s), w); d < bestD {
			best, bestD = w, d
		}
	}
	if best == "" {
		return ""
	}
	return fmt.Sprintf(" (did you mean %q?)", best)
}

// distance is the edit distance between a and b.
func distance(a, b string) int {
	prev := make([]int, len(b)+1)
	for j := range prev {
		prev[j] = j
	}
	for i := 1; i <= len(a); i++ {
		cur := make([]int, len(b)+1)
		cur[0] = i
		for j := 1; j <= len(b); j++ {
			cost := 1
			if a[i-1] == b[j-1] {
				cost = 0
			}
			cur[j] = min(prev[j]+1, cur[j-1]+1, prev[j-1]+cost)
		}
		prev = cur
	}
	return prev[len(b)]
}

func yamlMsg(err error) string {
	s := err.Error()
	s = strings.TrimPrefix(s, "yaml: ")
	if i := strings.Index(s, ": "); strings.HasPrefix(s, "line ") && i > 0 {
		s = s[i+2:]
	}
	return s
}

func yamlLine(err error) int {
	s := strings.TrimPrefix(err.Error(), "yaml: ")
	if strings.HasPrefix(s, "line ") {
		if n, e := strconv.Atoi(strings.TrimSuffix(strings.Fields(s)[1], ":")); e == nil {
			return n
		}
	}
	return 1
}

// sortedKeys is m's keys in order.
func sortedKeys[V any](m map[string]V) []string {
	ks := make([]string, 0, len(m))
	for k := range m {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return ks
}

// f0 is the first word of s.
func f0(s string) string {
	if f := strings.Fields(s); len(f) > 0 {
		return f[0]
	}
	return ""
}

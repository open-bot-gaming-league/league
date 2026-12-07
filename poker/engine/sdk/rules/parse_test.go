package rules

import (
	"strings"
	"testing"
)

func TestParseErrors(t *testing.T) {
	for _, c := range []struct {
		src  string
		want []string // each a line of the error, by its start
	}{
		{"rules:\n  - name: a\n    play: fold\nrules:\n  - name: b\n    play: call\n", []string{`f.yaml:4:1: "rules" is given twice here (first on line 1)`}},
		{"rules:\n  - name: a\n    when: {street: flop, street: turn}\n    play: fold\n", []string{`f.yaml:3:26: "street" is given twice here (first on line 3)`}},
		{"rules:\n  - name: a\n    play: fold\n---\nrules:\n  - name: b\n    play: call\n", []string{`f.yaml:4:1: a second YAML document (after ---)`}},
		{"rules:\n  - name: a\n    play: fold\n---\nrules: [\n", []string{`f.yaml:5:1: not YAML`}},
		{"rulez: []", []string{`f.yaml:1:1: unknown section "rulez" (did you mean "rules"?)`, "f.yaml:1:1: no rules: section"}},
		{"rules:\n  - name: a\n    when: {positon: BTN}\n    play: fold\n", []string{`f.yaml:3:12: rule "a": unknown condition "positon" (did you mean "position"?)`}},
		{"rules:\n  - name: a\n    when: {position: BUTTON}\n    play: fold\n", []string{`f.yaml:3:22: rule "a": position: "BUTTON" is not a word for it; the words are UTG,`}},
		{"rules:\n  - name: a\n    when: {hand: \"top_pair, flush_draw\"}\n    play: fold\n", []string{`f.yaml:3:18: rule "a": hand "top_pair, flush_draw" is not a hand word or range`}},
		{"rules:\n  - name: a\n    when: {hand: toppair}\n    play: fold\n", []string{`f.yaml:3:18: rule "a": hand "toppair" is not a hand word (did you mean "top_pair"?)`}},
		{"rules:\n  - name: a\n    play: [bet 60%, call]\n", []string{`f.yaml:3:12: rule "a": row "bet 60%": bet needs a size`}},
		{"rules:\n  - name: a\n    play: [raise 3x 70%, call 40%]\n", []string{`f.yaml:3:11: rule "a": the rows' shares add to 110%; at most 100%`}},
		{"rules:\n  - name: a\n    play: [raise 3x 70%, call 20%]\n", []string{`f.yaml:3:11: rule "a": the rows' shares add to 90%; make them 100%`}},
		{"rules:\n  - name: a\n    when: {villain.vpip: \"> 40%\"}\n    play: fold\n", []string{`f.yaml:3:26: rule "a": vpip "> 40%": a stat needs its minimum sample`}},
		{"rules:\n  - name: a\n    when: {villain.vpip: \"> 40 min 30\"}\n    play: fold\n", []string{`rule "a": vpip "> 40 min 30": a share is 0 to 1 or a percent; did you mean 40%?`}},
		{"rules:\n  - name: a\n    when: {villain.vpipp: \"> 40% min 30\"}\n    play: fold\n", []string{`f.yaml:3:12: rule "a": "vpipp" is not a stat (did you mean "vpip"?)`}},
		{"rules:\n  - name: a\n    when: {villain: nit}\n    play: fold\n", []string{`f.yaml:3:21: rule "a": villain: "nit" is not a label; the labels: section defines them (this file defines none)`}},
		{"rules:\n  - name: a\n    kind: modifer\n    play: fold\n", []string{`f.yaml:3:11: rule "a": kind "modifer" (did you mean "modifier"?)`}},
		{"rules:\n  - name: a\n    kind: modifier\n    play: fold\n", []string{`f.yaml:4:11: rule "a": a modifier has adjust:, not play:`, `f.yaml:2:5: rule "a": a modifier needs adjust:`}},
		{"rules:\n  - name: a\n    play: fold\n  - name: a\n    play: call\n", []string{`f.yaml:4:5: rule "a": a second rule named "a" (the first is on line 2)`}},
		{"rules:\n  - name: a\n    when: {equity: \"> prize\"}\n    play: fold\n", []string{`f.yaml:3:20: rule "a": equity: "prize" (did you mean "price"?)`}},
		{"rules:\n  - name: a\n    play: raise 2.5bb +1bb/limpers\n", []string{`f.yaml:3:11: rule "a": row "raise 2.5bb +1bb/limpers": "+1bb/limpers": additions are`}},
		{"rules:\n  - name: a\n    play: raise 3x 60% pot\n", []string{`row "raise 3x 60% pot": "3x 60% pot": one size per row`}},
		{"rules:\n  - name: a\n    play: call 2bb\n", []string{`row "call 2bb": only bet or raise takes a size`}},
		{"rules:\n  - name: a\n    play: limp\n", []string{`row "limp": "limp" is not an action`}},
		{"rules:\n  - name: a\n    weight: 0\n    play: fold\n", []string{`f.yaml:3:13: rule "a": weight is a number above 0, not "0"`}},
		{"rules:\n  - name: a\n    when: {in_position: yes please}\n    play: fold\n", []string{`in_position is true or false`}},
		{"rules:\n  - name: a\n    when: {bet: tiny}\n    play: fold\n", []string{`f.yaml:3:17: rule "a": bet: "tiny" is not a band`}},
		{"rules:\n  - name: a\n    kind: modifier\n    adjust: {raise: lots}\n", []string{`adjust raise: "lots" is not a factor`}},
		{"rules:\n  - nmae: a\n    play: fold\n", []string{`f.yaml:2:5: unknown key "nmae" (did you mean "name"?)`, "f.yaml:2:5: a rule needs a name:"}},
		{"rules:\n  - name: a\n   play: fold\n", []string{"f.yaml:1:1: not YAML"}},
		{"labels:\n  nit: {vpip: \"< 15% min 50\"}\n  any: {vpip: \"< 15% min 50\"}\nrules:\n  - name: a\n    play: fold\n", []string{`f.yaml:3:3: label "any"`}},
		{"settings: {equity_samples: 0}\nrules:\n  - name: a\n    play: fold\n", []string{"f.yaml:1:28: equity_samples is a whole number from 1 to 100000"}},
	} {
		_, err := Parse("f.yaml", []byte(c.src))
		if err == nil {
			t.Errorf("%q parsed; want %q", c.src, c.want)
			continue
		}
		lines := strings.Split(err.Error(), "\n")
		if len(lines) != len(c.want) {
			t.Errorf("%q: %d problems, want %d:\n%v", c.src, len(lines), len(c.want), err)
			continue
		}
		for i, w := range c.want {
			if !strings.Contains(lines[i], w) {
				t.Errorf("%q: problem %d is\n  %s\nwant it to hold\n  %s", c.src, i, lines[i], w)
			}
		}
	}
}

func TestParseCollectsEveryProblem(t *testing.T) {
	src := "rules:\n  - name: a\n    when: {positon: BTN}\n    play: fold\n  - name: b\n    play: limp\n"
	_, err := Parse("f.yaml", []byte(src))
	if err == nil || len(err.(*ParseError).Problems) != 2 {
		t.Fatalf("want both rules' problems, got %v", err)
	}
}

func TestParseDefaults(t *testing.T) {
	b := book(t, `
labels:
  station: {vpip: "> 40% min 30"}
rules:
  - name: a
    play: [raise 3x 30%, call, fold]
  - name: b
    when: {street: flop, position: BB, villain: station}
    play: call
`)
	a := b.Rules[0]
	if a.Weight != 1 || a.Kind != Base || a.Play[1].Share != 0.35 || a.Play[2].Share != 0.35 {
		t.Errorf("rule a: weight %v kind %v shares %v %v; want 1, base, the rest split 35/35", a.Weight, a.Kind, a.Play[1].Share, a.Play[2].Share)
	}
	if w := b.Rules[1].Weight; w != 3 {
		t.Errorf("rule b weight %v, want 3 (its conditions)", w)
	}
}

package linkguard

import (
	"regexp"
	"slices"
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"
)

// refGrowthMax is the most characters a text may gain from writing out
// reference-link usages: a long definition used thousands of times would grow
// the output quadratically, in memory on the bridge, the one central mirror
// (#627). Past it a usage keeps its label and says "(link removed)" (links.py
// REF_GROWTH_MAX).
const refGrowthMax = 16384

// refState is what one pass over a text remembers: the growth so far and, per
// usage text and label, whether its definition is odd, so a long URL is judged
// once and not at every usage.
type refState struct {
	grown int
	odd   map[string]string
}

// refs writes out a reference link whose definition makes it odd: at its usage,
// as an odd inline link is; the definition line stays (links.py _refs).
func refs(text string) string {
	defs := definitions(text)
	if len(defs) == 0 {
		return text
	}
	r := []rune(text)
	shut, code, c := brackets(r), codeAt(r), newCursor(r)
	var out strings.Builder
	st := refState{odd: map[string]string{}}
	for i := 0; i < len(r); {
		var n int
		var rep string
		if to, ok := code[i]; ok {
			n, rep = to-i, string(r[i:to])
		} else if r[i] == '!' || r[i] == '[' {
			n, rep = usage(c, shut, i, defs, &st)
		}
		if n == 0 {
			out.WriteRune(r[i])
			i++
			continue
		}
		out.WriteString(rep)
		i += n
	}
	return out.String()
}

// usage is the token at i of the pass over reference links: a usage
// `[text][ref]`, `[text][]`, `[text]` (not before `(` or `:`) with the label of
// an odd definition.
func usage(c *cursor, shut []int, i int, defs map[string][]string, st *refState) (int, string) {
	text, end, ok := usageText(c, shut, i)
	if !ok {
		return 0, ""
	}
	ref, refEnd, ok := reference(c, shut, i, end)
	if !ok {
		return 0, ""
	}
	if ref == "" {
		ref = text
	}
	urls := defs[norm(ref)]
	if len(urls) == 0 {
		// an undefined ref makes no link: what follows the `[` is read on
		return 0, ""
	}
	if url := st.oddURL(text, ref, urls); url != "" {
		return refEnd - i, st.replaced(text, url, refEnd-i)
	}
	return refEnd - i, string(c.r[i:refEnd])
}

// usageText is the `[text]` of a usage at i and where it ends. Brackets inside the text
// count only before a ref, else the inner pair is the usage.
func usageText(c *cursor, shut []int, i int) (string, int, bool) {
	r, p := c.r, i
	if r[p] == '!' {
		p++
	}
	if text, end, ok := bracket(r, shut, p); ok {
		return text, end, true
	}
	k, found := c.pairs[p]
	if !found || k+1 >= len(r) || r[k+1] != '[' {
		return "", 0, false
	}
	return string(r[p+1 : k]), k + 1, true
}

// replaced is what stands for an odd usage of size runes: written out, or past the growth
// bound the label alone.
func (st *refState) replaced(text, url string, size int) string {
	if st.grown > refGrowthMax {
		return removed(text)
	}
	rep := writtenOut(text, url)
	d := utf8.RuneCountInString(rep) - size
	if st.grown+d > refGrowthMax {
		st.grown = refGrowthMax + 1
		return removed(text)
	}
	st.grown += d
	return rep
}

// reference reads what follows the text of a usage at i that ends at end: a `[ref]`,
// or nothing; false before a definition's `:` at its line's start and before an inline
// link's destination.
func reference(c *cursor, shut []int, i, end int) (string, int, bool) {
	r := c.r
	if ref, e, ok := bracket(r, shut, end); ok {
		return ref, e, true
	}
	if end < len(r) && r[end] == ':' && lineHead(r, i) || c.destination(end).ok {
		return "", 0, false
	}
	return "", end, true
}

// oddURL is the first of a label's URLs that is odd under text, "" for none.
func (st *refState) oddURL(text, ref string, urls []string) string {
	if len(urls) == 0 {
		return ""
	}
	key := text + "\x00" + ref
	found, seen := st.odd[key]
	if !seen {
		for _, url := range urls {
			if odd(text, url) {
				found = url
				break
			}
		}
		st.odd[key] = found
	}
	return found
}

// lineHead: nothing but blanks stands before i on its line.
func lineHead(r []rune, i int) bool {
	for i--; i >= 0 && r[i] != '\n'; i-- {
		if !isSpace(r[i]) {
			return false
		}
	}
	return true
}

// bracket reads `[text]` at p: text holds no bracket unescaped and no line
// break (a backslash takes the next character). It gives the text and the end.
// shut is from brackets.
func bracket(r []rune, shut []int, p int) (string, int, bool) {
	if p >= len(r) || r[p] != '[' || shut[p+1] < 0 {
		return "", 0, false
	}
	k := shut[p+1]
	return string(r[p+1 : k]), k + 1, true
}

// brackets gives for each position the `]` a label read from there ends at, -1
// where it meets a bracket or a line break or the end first: one pass from the
// back, so that `[\` repeated does not read to the end from every `[`.
func brackets(r []rune) []int {
	shut := make([]int, len(r)+2)
	shut[len(r)], shut[len(r)+1] = -1, -1
	for k := len(r) - 1; k >= 0; k-- {
		switch r[k] {
		case '\\':
			shut[k] = shut[k+2]
		case ']':
			shut[k] = k
		case '[', '\n':
			shut[k] = -1
		default:
			shut[k] = shut[k+1]
		}
	}
	return shut
}

// norm is a reference label as CommonMark matches it: blanks folded, case
// folded (simple folding, `ß` as `ss`).
func norm(ref string) string {
	var b strings.Builder
	for i, f := range strings.FieldsFunc(ref, isSpace) {
		if i > 0 {
			b.WriteByte(' ')
		}
		for _, c := range f {
			if c == 'ß' {
				b.WriteString("ss")
				continue
			}
			b.WriteRune(fold(c))
		}
	}
	return b.String()
}

func fold(c rune) rune {
	least := c
	for f := unicode.SimpleFold(c); f != c; f = unicode.SimpleFold(f) {
		least = min(least, f)
	}
	return least
}

// definitions are the URLs of the `[ref]: url` lines, by normalised label. A
// definition also counts behind quote and list marks and in code: Mattermost may
// read it there, so any of a label's may be the one.
func definitions(text string) map[string][]string {
	defs := map[string][]string{}
	code := CodeRanges(text)
	for _, at := range definitionRE.FindAllStringSubmatchIndex(text, -1) {
		k := sort.Search(len(code), func(k int) bool { return code[k].To > at[0] })
		if k < len(code) && code[k].From <= at[0] {
			continue
		}
		m := submatches(text, at)
		label, url := norm(m[1]), m[2]+m[3]
		if !slices.Contains(defs[label], url) {
			defs[label] = append(defs[label], url)
		}
	}
	return defs
}

// submatches are the texts of a match's groups, "" for one that did not take part.
func submatches(text string, at []int) []string {
	out := make([]string, len(at)/2)
	for i := range out {
		if at[2*i] >= 0 {
			out[i] = text[at[2*i]:at[2*i+1]]
		}
	}
	return out
}

var definitionRE = regexp.MustCompile("(?m)^(?:[ \t]*(?:>|[-+*]|\\d{1,9}[.)]))*[ \t]*\\[([^\\]\n]+)\\]:[ \t]*" +
	`(?:\n(?:[ \t]*>)*[ \t]*)?(?:<([^<>\n]*)>|([^\s\p{Z}]+))` +
	`(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t\r]*$`)

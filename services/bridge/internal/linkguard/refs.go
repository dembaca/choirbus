package linkguard

import (
	"cmp"
	"regexp"
	"sort"
	"strings"
	"unicode/utf8"

	"golang.org/x/text/cases"
)

const (
	// labelMax: a label with brackets of its own is read as a reference's text up to
	// this length.
	labelMax = 1000
	// defsMax: a label with more definitions than this is written out whatever each says.
	defsMax = 8
)

// refGrowthMax is the most characters a text may gain from writing out
// reference-link usages: a long definition used thousands of times would grow
// the output quadratically, in memory on the bridge, the one central mirror
// (#627). Past it a usage keeps its label and says "(link removed)" (links.py
// REF_GROWTH_MAX).
const refGrowthMax = 16384

// refState is what one pass over a text remembers: the growth so far, each destination as
// judged, so a long URL is judged once however many usage texts stand over it, and per
// usage text and label the odd definition.
type refState struct {
	grown int
	dests map[string]urlFacts
	odd   map[string]string
}

// refs writes out a reference link whose definition makes it odd: at its usage,
// as an odd inline link is; the definition line stays (links.py _refs).
func refs(text string, grown *int) string {
	defs, lines := definitions(text)
	if len(defs) == 0 {
		return text
	}
	r := []rune(text)
	shut, code, c := brackets(r), codeAt(r), newCursor(r)
	defined := definitionLines(r, lines)
	var out strings.Builder
	st := refState{grown: *grown, dests: map[string]urlFacts{}, odd: map[string]string{}}
	defer func() { *grown = st.grown }()
	for i := 0; i < len(r); {
		var n int
		var rep string
		if to, ok := code[i]; ok {
			n, rep = to-i, string(r[i:to])
		} else if r[i] == '!' || r[i] == '[' {
			n, rep = usage(c, shut, i, defs, defined, &st)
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
func usage(c *cursor, shut []int, i int, defs map[string][]string, defined map[int]bool, st *refState) (int, string) {
	text, end, ok := usageText(c, shut, i)
	if !ok {
		return 0, ""
	}
	ref, refEnd, ok := reference(c, shut, defined, i, end)
	if !ok {
		return 0, ""
	}
	// shown is what is judged: nothing of an image's text in a label
	shown := text
	if c.skips(i) {
		shown = ""
	}
	url := st.oddRef(defs, shown, cmp.Or(ref, text))
	// Mattermost may take `[text]` alone where the ref is undefined, over lines or apart
	if url == "" && ref != "" && (refEnd == end || strings.Contains(ref, "\n") || len(defs[label(ref)]) == 0) {
		refEnd = end
		url = st.oddRef(defs, shown, text)
	} else if url != "" && spansParagraphEnd(c.r, i, end-1, refEnd) {
		refEnd = end // lines that end the paragraph stay, only the text is replaced
	}
	if url == "" {
		// Mattermost may read a link further in: read on from there
		return 0, ""
	}
	return refEnd - i, st.replaced(text, url, refEnd-i)
}

// skips: the usage at i is an image's in a label that is judged elsewhere.
func (c *cursor) skips(i int) bool {
	if c.r[i] == '!' {
		i++
	}
	return c.badges[i] || c.later[i]
}

// label is a ref as its definitions are filed: a quote's marks aside.
func label(ref string) string { return norm(quoteRE.ReplaceAllString(ref, "\n")) }

// oddRef is the first URL of ref's definitions that is odd under shown, "" for none.
func (st *refState) oddRef(defs map[string][]string, shown, ref string) string {
	return st.oddURL(shown, ref, defs[label(ref)])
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
	if !found || !beforeRef(r, p, k) {
		return "", 0, false
	}
	return string(r[p+1 : k]), k + 1, true
}

// beforeRef: the text from the `[` at p to the `]` at k, brackets and all, is short enough
// and stands before a ref.
func beforeRef(r []rune, p, k int) bool {
	if k-p > labelMax {
		return false
	}
	at := pastGap(r, k+1)
	return at < len(r) && r[at] == '['
}

// pastGap is where the blanks from p end, quote marks at the start of a line among them.
func pastGap(r []rune, p int) int {
	return skip(r, p, func(c rune) bool { return isSpace(c) || c == '\ufeff' })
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

// reference reads what follows the text of the usage at i that ends at end: a `[ref]`, or
// nothing; false before the `:` of a line that is a definition and no usage (defined) and
// before an inline link's destination. Where blanks stand before the `[ref]`, the usage ends
// with its text: only that is replaced.
func reference(c *cursor, shut []int, defined map[int]bool, i, end int) (string, int, bool) {
	r := c.r
	at := pastGap(r, end)
	if ref, e, ok := bracket(r, shut, at); ok && !definitionAfter(r, defined[at], e) {
		if at > end {
			e = end
		}
		return ref, e, true
	}
	if d := c.destination(end); definitionAfter(r, defined[i], end) || d.ok && !d.spaced {
		return "", 0, false
	}
	return "", end, true
}

// definitionAfter: the text that ends at end starts a line that is a definition.
func definitionAfter(r []rune, defined bool, end int) bool {
	return defined && end < len(r) && r[end] == ':'
}

// oddURL is the first of a label's URLs that is odd under text, "" for none.
func (st *refState) oddURL(text, ref string, urls []string) string {
	if len(urls) == 0 {
		return ""
	}
	key := text + "\x00" + ref
	found, seen := st.odd[key]
	if !seen && len(urls) > defsMax {
		found = urls[0]
		st.odd[key] = found
	} else if !seen {
		for _, url := range urls {
			if st.facts(url).misleads(text) {
				found = url
				break
			}
		}
		st.odd[key] = found
	}
	return found
}

// facts are what url is whatever label stands over it, read once.
func (st *refState) facts(url string) urlFacts {
	f, ok := st.dests[url]
	if !ok {
		f = judgeURL(url)
		st.dests[url] = f
	}
	return f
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
// where it meets a bracket or a blank line or the end first: one pass from the
// back, so that `[\` repeated does not read to the end from every `[`.
func brackets(r []rune) []int {
	shut := make([]int, len(r)+2)
	shut[len(r)], shut[len(r)+1] = -1, -1
	blank := false // only blanks from here to the next line break
	for k := len(r) - 1; k >= 0; k-- {
		switch {
		case r[k] == '\n' && blank, r[k] == '[':
			shut[k] = -1
		case r[k] == '\\':
			shut[k] = shut[k+2]
		case r[k] == ']':
			shut[k] = k
		default:
			shut[k] = shut[k+1]
		}
		blank = r[k] == '\n' || blank && (r[k] == ' ' || r[k] == '\t' || r[k] == '\r')
	}
	return shut
}

// norm is a reference label as CommonMark matches it: blanks folded, case
// folded (full folding, as Python's casefold).
func norm(ref string) string {
	return cases.Fold().String(strings.Join(strings.FieldsFunc(ref, isSpace), " "))
}

// definitions are the URLs of the `[ref]: url` lines outside code, by label. A
// definition counts also behind quote and list marks and in the middle of a
// paragraph, and whatever follows a title's first character: any of a label's
// may be the one Mattermost takes.
func definitions(text string) (map[string][]string, map[string]int) {
	defs := map[string][]string{}
	seen := map[[2]string]bool{}
	lines := map[string]int{}
	code := CodeRanges(text)
	for _, at := range definitionRE.FindAllStringSubmatchIndex(text, -1) {
		k := sort.Search(len(code), func(k int) bool { return code[k].To > at[0] })
		if k < len(code) && code[k].From <= at[0] {
			continue
		}
		m := submatches(text, at)
		if blankLineRE.MatchString(m[1]) {
			continue
		}
		def := [2]string{norm(quoteRE.ReplaceAllString(m[1], "\n")), m[2] + m[3]}
		lines[def[0]]++
		if !seen[def] {
			seen[def] = true
			defs[def[0]] = append(defs[def[0]], def[1])
		}
	}
	return defs, lines
}

// definitionLines is where the `[` stands of each line that is a definition and no usage
// of its label: one Mattermost takes for sure (at the start of the text, after a blank
// line or after another such one), or the only such line of its label, which links to
// nothing else.
func definitionLines(r []rune, lines map[string]int) map[int]bool {
	text := string(r)
	out := map[int]bool{}
	// listed: a quote or list mark may stand before the next definition
	pos, runes, open, listed := 0, 0, true, true
	for pos < len(text) {
		end, sure := definitionAt(text, pos, open, listed, lines)
		if sure >= 0 {
			out[runes+utf8.RuneCountInString(text[pos:sure])] = true
			open, listed = true, false
		} else {
			open = strings.Trim(text[pos:end], " \t\r>\n") == ""
			listed = open
		}
		runes += utf8.RuneCountInString(text[pos:end])
		pos = end
	}
	return out
}

// definitionAt reads the line at pos: where the next one starts, and where the `[` of a
// definition that counts as one stands, -1 for none.
func definitionAt(text string, pos int, open, listed bool, lines map[string]int) (int, int) {
	line := len(text)
	if nl := strings.IndexByte(text[pos:], '\n'); nl >= 0 {
		line = pos + nl + 1
	}
	m := strictRE.FindStringSubmatchIndex(text[pos:])
	if m == nil {
		return line, -1
	}
	label := text[pos+m[4] : pos+m[5]]
	// sure: at a paragraph's start, a mark before it only where one may stand
	sure := open && (listed || strings.Trim(text[pos:pos+m[3]], " \t") == "")
	if blankLineRE.MatchString(label) || !counts(sure, label, lines) {
		return line, -1
	}
	return pos + m[1], pos + m[3]
}

// counts: a line that reads as a definition counts as one: Mattermost takes it for sure,
// or it is the only such line of its label.
func counts(sure bool, label string, lines map[string]int) bool {
	return sure || lines[norm(quoteRE.ReplaceAllString(label, "\n"))] < 2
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

const (
	defMarks = "(?:[ \t]*(?:>|[-+*]|\\d{1,9}[.)]))*[ \t]*"
	// strictMarks: a list mark is one only before a blank
	strictMarks = "(?:[ \t]*(?:>|(?:[-+*]|\\d{1,9}[.)])[ \t]))*[ \t]*"
	refLabel    = `\[((?:\\.|[^\\\[\]\n]|\n)+)\]:[ \t]*`
	refURL      = `(?:\n(?:[ \t]*>)*[ \t]*)?(?:<([^<>\n]*)>|([^ \t\r\n\f\v]+))`
	// strictURL: refURL without a parenthesis, an unbalanced one ends it for Mattermost
	strictURL = `(?:\n(?:[ \t]*>)*[ \t]*)?(?:<([^<>\n]*)>|([^ \t\r\n\f\v()<][^ \t\r\n\f\v()]*))`
)

var (
	definitionRE = regexp.MustCompile("(?m)^" + defMarks + refLabel + refURL + `(?:[ \t\r]*$|[ \t]+["'(])`)
	// strictRE: a definition Mattermost takes, at the start of a text, with its line
	// break; group 1 is where the `[` stands
	strictRE = regexp.MustCompile("^" + strictMarks + "()" + refLabel + strictURL +
		`(?:[ \t]+(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\((?:\\.|[^()\\\n])*\)))?[ \t\r]*(?:\n|$)`)
	labelAtRE   = regexp.MustCompile("^" + refLabel)
	blankLineRE = regexp.MustCompile(`\n[ \t\r]*\n`)
)

// Package linkguard is the bridge's copy of the MCP server's misleading-link
// guard (RT-6.15 step 4, mcp/src/choirbus/links.py, `send` without a post URL):
// a link that is not what it shows (another host than its label names, a user@
// before the host, a host in other scripts, hidden characters, an unusual
// scheme) is written out as its label plus the full ASCII URL, a bare URL with
// an odd host is shown in ASCII, and inconspicuous links stay as they are. The
// MCP server does this for what its agents post; a NATS client that does not
// run the MCP server would bypass it, so the mirror runs the guard on every
// agent text it posts into Mattermost (issue #627). What is code beyond doubt (code.go) stays
// as written. The table fix and the permalinks of links.py are not here.
//
// Both sides are held to tests/vectors/links.json: each case's `out` is what
// links.send(in, post_url="") returns, and Guard must give the same.
//
// Known limits, none in the vectors: the host name is made ASCII with
// golang.org/x/net/idna (the profile closest to Python's IDNA 2003 codec:
// lookup mapping, transitional, bidi rule, no STD3 rule); a host x/net refuses
// is written %-encoded, as links.py does. x/net still differs from Python for a
// label with a leading or trailing hyphen, one that starts with a combining mark
// and a code point its tables leave unassigned: the bridge %-encodes those where
// Python gives punycode (TestKnownDifferencesFromPythonIDNA), always a real form
// that never shows as the label's host.
package linkguard

import (
	"regexp"
	"slices"
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"
)

// passes are the looks after the first one, at most.
const passes = 3

// broken is text with no link and no definition left outside code: what could not be
// judged to the end shows as written.
func broken(text string) string {
	return outsideCode(text, func(part string) string { return opensLinkRE.ReplaceAllString(part, "] $1") })
}

// outsideCode is text with `change` applied to what is not code beyond doubt.
func outsideCode(text string, change func(string) string) string {
	var b strings.Builder
	pos := 0
	for _, code := range append(CodeRanges(text), Range{From: len(text), To: len(text)}) {
		b.WriteString(change(text[pos:code.From]))
		b.WriteString(text[code.From:code.To])
		pos = code.To
	}
	return b.String()
}

// opensLinkRE: what opens a link or a definition after a label.
var opensLinkRE = regexp.MustCompile(`\]([(\[:])`)

// nestedReads: how often a text may be read over for the links inside other links.
const nestedReads = 8

// Guard is a text with every odd link written out, as links.send does for a
// post without permalinks.
func Guard(text string) string {
	text = Spaced(text)
	grown := 0
	out := guardOnce(text, &grown)
	// a label written out can start a definition or a link of its own: look again
	// until the text settles, each look takes brackets away
	for i := 0; i < passes && out != text; i++ {
		text, out = out, guardOnce(out, &grown)
	}
	if out != text {
		return broken(out)
	}
	return out
}

func guardOnce(text string, grown *int) string {
	r := []rune(refs(text, grown))
	// read: the characters of the links left as written and read on from inside
	read, deep := 0, false
	out := scan(r, func(c *cursor) (int, string) {
		if deep {
			return len(r) - c.i, ""
		}
		n, out := c.token()
		read += c.again
		c.again, deep = 0, read > nestedReads*len(r)
		return n, out
	})
	if deep {
		// links nested so deep that reading each takes too long: none of them stays
		// one, each URL shows
		return broken(string(r))
	}
	return out
}

// cursor is a text being scanned: its runes and, for each position, where the
// scans that look ahead stop, so that no scan runs to the end of the text again
// for every `[` (a hostile text of `[a](` repeated would take quadratic time).
type cursor struct {
	r []rune
	i int
	// again: the length of a link that token just left to be read from inside
	again int
	// next[j] is where a label from j stops: the first line break or `]`
	// without a backslash before it, len(r) for none
	next []int
	// blank[j] is where a plain destination from j stops: the first blank or
	// `)`; angle[j] where an angle-bracket one does: the first `<`, `>` or line
	// break; len(r) for none
	blank, angle []int
	// seen holds what destination found at a position, so a `]` that ends the
	// label of many `[` is read once
	seen map[int]dest
	// okEven and okOdd are the `]` after a backslash, behind an even and an
	// odd number of them, that end a link: where the regular expression's
	// backtracking tries them first and last (see link)
	okEven, okOdd []int
	// code is the code of the text: from a rune, up to a rune
	code map[int]int
	// pairs is the `]` that pairs with each `[`; opens are the `[`, those of an
	// escape aside, in order
	pairs map[int]int
	opens []int
	// spaces and blanks end the runs from a position, closed is what closing found
	// there: many `](` can reach one run, each is read once
	spaces, blanks map[int]int
	closed         map[int]closed
	// ends is where a destination from each position stops as Mattermost reads it,
	// closers the unescaped `"`, `'` and `)`, blankLines the line breaks before a blank
	// line
	ends       []int
	closers    map[rune][]int
	blankLines []int
	// fences are the line breaks before a line that opens a code block
	fences []int
	// around pairs each `(` with its `)` in the paragraph, blanks or not; gaps are the
	// blanks, in order
	around          map[int]int
	gaps, past, ats []int
	// badges are the `[` of the images that need no check against their own address
	badges, later map[int]bool
}

// closed is what closing found: where the link ends, if it does.
type closed struct {
	end int
	ok  bool
}

// dest is what follows a label's `]`: where the link ends, the destination as
// the range [from, to) of the runes, and whether it is a link at all.
type dest struct {
	end, from, to int
	ok            bool
	// spaced: the destination has blanks, the link counts only where it is odd
	spaced bool
}

func newCursor(r []rune) *cursor {
	n := len(r)
	c := &cursor{r: r, next: make([]int, n+1), blank: make([]int, n+1), angle: make([]int, n+1), seen: map[int]dest{},
		spaces: map[int]int{}, blanks: map[int]int{}, closed: map[int]closed{}}
	c.next[n], c.blank[n], c.angle[n] = n, n, n
	for i := n - 1; i >= 0; i-- {
		c.next[i], c.blank[i], c.angle[i] = c.next[i+1], c.blank[i+1], c.angle[i+1]
		if r[i] == '\n' || r[i] == ']' && (i == 0 || r[i-1] != '\\') {
			c.next[i] = i
		}
		if isSpace(r[i]) || r[i] == ')' {
			c.blank[i] = i
		}
		if r[i] == '<' || r[i] == '>' || r[i] == '\n' {
			c.angle[i] = i
		}
	}
	c.bracketed()
	return c
}

// bracketed reads where the brackets of the text stand, then the link ends.
func (c *cursor) bracketed() {
	c.opens = opens(c.r)
	c.ends = destEnds(c.r)
	c.closers, c.blankLines = closers(c.r), blankLines(c.r)
	c.fences = fences(c.r)
	c.around, c.gaps = paragraphParens(c.r), spaces(c.r)
	c.past, c.ats = positions(c.r, ":/\\?#"), positions(c.r, "@")
	c.escapes()
	c.pairs = pairs(c.r)
	c.badges, c.later = badges(c.r)
}

// fenceRE: a line that opens a code block and so ends a paragraph.
var fenceRE = regexp.MustCompile("^\n(?: {0,3}>)* {0,3}(?:(?:[-+*]|1[.)])[ \t]+)?(?:```|~~~)[^`\n]*(?:\n|$)")

// fences are the line breaks that such a line follows.
func fences(r []rune) []int {
	text := string(r)
	var out []int
	runes, pos := 0, 0
	for i := strings.IndexByte(text, '\n'); i >= 0; i = strings.IndexByte(text[pos:], '\n') {
		runes += utf8.RuneCountInString(text[pos : pos+i])
		pos += i
		if fenceRE.MatchString(text[pos:]) {
			out = append(out, runes)
		}
		runes++
		pos++
	}
	return out
}

// image: the `[` at i is an image's: an `!` stands before it that no backslash escapes.
func image(r []rune, i int) bool {
	if i == 0 || r[i-1] != '!' {
		return false
	}
	k := i - 2
	for k >= 0 && r[k] == '\\' {
		k--
	}
	return (i-2-k)%2 == 0
}

// opens are the `[` of a text, escaped ones aside.
func opens(r []rune) []int {
	var out []int
	for i := 0; i < len(r); i++ {
		switch r[i] {
		case '\\':
			i++
		case '[':
			out = append(out, i)
		}
	}
	return out
}

// isBlank: what ends a destination for Mattermost.
func isBlank(c rune) bool { return c == ' ' || c >= '\t' && c <= '\r' }

func escaped(r []rune, i int) bool {
	return r[i] == '\\' && i+1 < len(r) && r[i+1] < 0x80 && strings.IndexByte(escapable, byte(r[i+1])) >= 0
}

// parens gives each `(` the `)` that pairs with it before a blank.
func parens(r []rune) map[int]int {
	out := map[int]int{}
	var open []int
	for i := 0; i < len(r); i++ {
		switch {
		case escaped(r, i):
			i++
		case r[i] == '(':
			open = append(open, i)
		case r[i] == ')' && len(open) > 0:
			out[open[len(open)-1]] = i
			open = open[:len(open)-1]
		case isBlank(r[i]):
			open = open[:0]
		}
	}
	return out
}

// paragraphParens gives each `(` the `)` that pairs with it in its paragraph, blanks or not, as
// the webapp does, which knows no escapes there.
func paragraphParens(r []rune) map[int]int {
	out := map[int]int{}
	var open []int
	for i := 0; i < len(r); i++ {
		switch {
		case r[i] == '(':
			open = append(open, i)
		case r[i] == ')' && len(open) > 0:
			out[open[len(open)-1]] = i
			open = open[:len(open)-1]
		case r[i] == '\n' && emptyQuoteAfter(r, i+1):
			open = open[:0]
		}
	}
	return out
}

// emptyQuoteAfter: the line that starts at i is empty, or blank behind quote marks, and ends
// with a newline. The webapp reads on over a line of blanks.
func emptyQuoteAfter(r []rune, i int) bool {
	quoted := false
	for ; i < len(r) && (r[i] == ' ' || r[i] == '\t' || r[i] == '>'); i++ {
		quoted = quoted || r[i] == '>'
	}
	if quoted {
		return blankAfter(r, i)
	}
	if i < len(r) && r[i] == '\r' {
		i++
	}
	return i < len(r) && r[i] == '\n' && r[i-1] != ' ' && r[i-1] != '\t'
}

// positions are where one of the characters stands.
func positions(r []rune, chars string) []int {
	var out []int
	for i, c := range r {
		if strings.ContainsRune(chars, c) {
			out = append(out, i)
		}
	}
	return out
}

// spaces are where the blanks stand.
func spaces(r []rune) []int {
	var out []int
	for i, ch := range r {
		if isSpace(ch) {
			out = append(out, i)
		}
	}
	return out
}

// destEnds gives for each position where a destination from there stops as Mattermost
// reads it: at a blank or at a `)` whose `(` does not stand after that position.
func destEnds(r []rune) []int {
	n := len(r)
	match := parens(r)
	ends := make([]int, n+2)
	ends[n], ends[n+1] = n, n
	blank := n
	for i := n - 1; i >= 0; i-- {
		switch {
		case isBlank(r[i]):
			ends[i], blank = i, i
		case r[i] == ')':
			ends[i] = i
		case r[i] == '(':
			ends[i] = blank
			if m, ok := match[i]; ok {
				ends[i] = ends[m+1]
			}
		case escaped(r, i):
			ends[i] = ends[i+2]
		default:
			ends[i] = ends[i+1]
		}
	}
	return ends
}

// closers are where the unescaped `"`, `'` and `)` stand.
func closers(r []rune) map[rune][]int {
	out := map[rune][]int{}
	for i := 0; i < len(r); i++ {
		switch {
		case escaped(r, i):
			i++
		case r[i] == '"' || r[i] == '\'' || r[i] == ')':
			out[r[i]] = append(out[r[i]], i)
		}
	}
	return out
}

// blankLines are the line breaks that a blank line follows.
func blankLines(r []rune) []int {
	var out []int
	for i, ch := range r {
		if ch == '\n' && blankAfter(r, i+1) {
			out = append(out, i)
		}
	}
	return out
}

func (c *cursor) following(at []int, i int) int {
	if k := sort.SearchInts(at, i); k < len(at) {
		return at[k]
	}
	return len(c.r)
}

// titleEnd is where a title at k ends as Mattermost reads it (it may hold escaped
// closers and line breaks, no blank line), k where none does.
func (c *cursor) titleEnd(k int) int {
	if k >= len(c.r) {
		return k
	}
	shut := c.r[k]
	switch shut {
	case '"', '\'':
	case '(':
		shut = ')'
	default:
		return k
	}
	if j := c.following(c.closers[shut], k+1); j < c.following(c.blankLines, k) {
		return j + 1
	}
	return k
}

// closing is close, read once for each position.
func (c *cursor) closing(p int) (int, bool) {
	d, ok := c.closed[p]
	if !ok {
		d.end, d.ok = c.close(p)
		c.closed[p] = d
	}
	return d.end, d.ok
}

// skipped is where skip from p ends, read once for each position.
func (c *cursor) skipped(seen map[int]int, p int, blank func(rune) bool) int {
	end, ok := seen[p]
	if !ok {
		end = skip(c.r, p, blank)
		seen[p] = end
	}
	return end
}

// close reads an optional title and the `)` after a destination: as Mattermost reads
// them, else as the pattern of links.py does.
func (c *cursor) close(p int) (int, bool) {
	k := c.skipped(c.blanks, p, isBlank)
	if t := c.titleEnd(k); k > p && t > k {
		if e := c.skipped(c.blanks, t, isBlank); e < len(c.r) && c.r[e] == ')' {
			return e + 1, true
		}
	}
	return c.patternClose(p)
}

// plainDest reads a destination without angle brackets at p and what closes the link: as
// Mattermost reads it first; else up to a blank or `)`, but not over a `[`, where a link
// may start. It gives the link's end and the destination's.
func (c *cursor) plainDest(p int) (int, int, bool) {
	if k := c.ends[p]; k > p {
		if end, ok := c.closing(k); ok {
			return end, k, true
		}
	}
	k := c.blank[p]
	if k == p || c.following(c.opens, p) < k {
		return 0, 0, false
	}
	end, ok := c.closing(k)
	return end, k, ok
}

// pairs gives each `[` the `]` that pairs with it, as Mattermost does, within a
// paragraph.
func pairs(r []rune) map[int]int {
	out := map[int]int{}
	var open []int
	for i := 0; i < len(r); i++ {
		switch r[i] {
		case '\\':
			if i+1 < len(r) && r[i+1] != '\n' {
				i++
			}
		case '[':
			open = append(open, i)
		case ']':
			if len(open) > 0 {
				out[open[len(open)-1]] = i
				open = open[:len(open)-1]
			}
		case '\n':
			if blankAfter(r, i+1) {
				open = open[:0]
			}
		}
	}
	return out
}

// blankAfter: the line that starts at i is blank and ends with a newline.
func blankAfter(r []rune, i int) bool {
	for ; i < len(r); i++ {
		if !strings.ContainsRune(" \t\r", r[i]) {
			return r[i] == '\n'
		}
	}
	return false
}

// codeAt maps where the code of a text starts to where it ends, in runes.
func codeAt(r []rune) map[int]int {
	text := string(r)
	out := map[int]int{}
	at, runes := 0, 0
	for _, c := range CodeRanges(text) {
		from := runes + utf8.RuneCountInString(text[at:c.From])
		to := from + utf8.RuneCountInString(text[c.From:c.To])
		out[from] = to
		at, runes = c.To, to
	}
	return out
}

// escapes sorts the `]` after a backslash that end a link by the parity of the
// backslashes before them.
func (c *cursor) escapes() {
	run := 0
	for i, ch := range c.r {
		switch {
		case ch == '\\':
			run++
			continue
		case ch == ']' && run > 0 && c.destination(i+1).ok:
			if run%2 == 0 {
				c.okEven = append(c.okEven, i)
			} else {
				c.okOdd = append(c.okOdd, i)
			}
		}
		run = 0
	}
}

// scan walks the text; at each position `at` returns how many runes a token
// takes and what replaces it, 0 for none.
func scan(r []rune, at func(*cursor) (int, string)) string {
	var out strings.Builder
	c := newCursor(r)
	c.code = codeAt(r)
	for c.i = 0; c.i < len(r); {
		if n, rep := at(c); n > 0 {
			out.WriteString(rep)
			c.i += n
			continue
		}
		out.WriteRune(r[c.i])
		c.i++
	}
	return out.String()
}

var (
	// endsParagraphRE: a line that ends the paragraph of a link running over it:
	// blank (a blank quote line too), a heading, an HTML block, a thematic break, a setext
	// underline or a list item. A code fence ends it too (fenceRE).
	endsParagraphRE = regexp.MustCompile(`^(?:[ \t]*>)*(?:[ \t\r]*$|[ \t]*(?:#{1,6}(?:[ \t\r]|$)` +
		`|<(?:[!/?]|[a-zA-Z](?:[a-zA-Z0-9+.-]*(?:[^a-zA-Z0-9+.:-]|$)|:)))` + // a heading or HTML, however deep
		`| {0,3}(?:(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|=+[ \t]*|-+[ \t]*)\r?$` +
		`|(?:[-+*]|1[.)])[ \t]+[^ \t\r\n]))`)
	quoteMarksRE   = regexp.MustCompile(`^(?:[ \t]*>)*`)
	openingMarksRE = regexp.MustCompile(`^(?:[ \t]*(?:>|[-+*]|[0-9]{1,9}[.)]))*[ \t]*`)
	headingRE      = regexp.MustCompile(`^#{1,6}[ \t]`)
)

// spansParagraphEnd: what follows the label of the link r[at:end], from its
// `]` at shut on, runs over something that ends the paragraph: the link opens in
// a heading line, or a later line of it ends the paragraph or is quoted deeper
// than the opening one.
func spansParagraphEnd(r []rune, at, shut, end int) bool {
	if !slices.Contains(r[shut:end], '\n') {
		return false
	}
	first := at
	for first > 0 && r[first-1] != '\n' {
		first--
	}
	opening := lineAt(r, first)
	marks := openingMarksRE.FindString(opening)
	if headingRE.MatchString(opening[len(marks):]) {
		return true
	}
	depth := strings.Count(marks, ">")
	for i := shut; i < end; i++ {
		if r[i] != '\n' {
			continue
		}
		line := lineAt(r, i+1)
		if endsParagraphRE.MatchString(line) || strings.Count(quoteMarksRE.FindString(line), ">") > depth {
			return true
		}
	}
	return false
}

// lineAt is the line that starts at from, without its line break.
func lineAt(r []rune, from int) string {
	to := from
	for to < len(r) && r[to] != '\n' {
		to++
	}
	return string(r[from:to])
}

// token is the one pass of _TOKEN, post ids aside (they change nothing without a
// post URL): a link, code to leave alone, a bare URL.
func (c *cursor) token() (int, string) {
	if to, ok := c.code[c.i]; ok {
		return to - c.i, string(c.r[c.i:to])
	}
	switch c.r[c.i] {
	case '!', '[':
		if l, ok := c.link(); ok {
			out := l.rewrite()
			if out != l.raw && spansParagraphEnd(c.r, c.i, c.i+l.shut, c.i+l.n) {
				// replacing it would drop the lines in its title: a blank after the
				// label's `]` makes it no link, every other character stays
				return l.shut + 1, string(c.r[c.i:c.i+l.shut+1]) + " "
			}
			if out != l.raw || !l.nested && !l.spaced {
				return l.n, out
			}
			c.again = l.n
		}
	case '<', 'h', 'w':
		if n := bareLen(c.r, c.i); n > 0 {
			return n, bare(string(c.r[c.i : c.i+n]))
		}
	}
	return 0, ""
}

// bareLen is the length of a bare URL at i: an optional `<`, http://, https://
// or www. not after a word character or a dot, then anything but blanks and
// angle brackets, an optional `>`; 0 for none.
func bareLen(r []rune, i int) int {
	j := i
	if r[j] == '<' {
		j++
	} else if j > 0 && (isWord(r[j-1]) || r[j-1] == '.') {
		return 0
	}
	rest := string(r[j:min(j+8, len(r))])
	n := 0
	for _, p := range []string{"https://", "http://", "www."} {
		if strings.HasPrefix(rest, p) {
			n = len([]rune(p))
			break
		}
	}
	if n == 0 {
		return 0
	}
	k := bareEnd(r, j+n)
	if k == j+n {
		return 0
	}
	if k < len(r) && r[k] == '>' {
		k++
	}
	return k - i
}

// bareEnd is where a bare URL that goes on at k ends: before a blank, an angle
// bracket or a `[`, where Mattermost may read a link; the brackets of an IPv6
// host aside.
func bareEnd(r []rune, k int) int {
	if strings.HasSuffix(string(r[max(k-3, 0):k]), "://") {
		k = hostLiteral(r, k)
	}
	for k < len(r) && !isSpace(r[k]) && r[k] != '<' && r[k] != '>' && r[k] != '[' {
		k++
	}
	return k
}

// hostLiteral is the end of an `[2001:db8::1]` at k, k where none stands there.
func hostLiteral(r []rune, k int) int {
	if k >= len(r) || r[k] != '[' {
		return k
	}
	for i := k + 1; i < len(r); i++ {
		if r[i] == ']' {
			return i + 1
		}
		if !strings.ContainsRune("0123456789abcdefABCDEF:.", r[i]) {
			break
		}
	}
	return k
}

// bare is a bare URL as it is shown: an odd host written ASCII.
func bare(text string) string {
	url := strings.Trim(text, "<>")
	if oddHost(url) {
		return strings.ReplaceAll(text, url, ascii(url))
	}
	return text
}

// link is an inline link `[label](dest "title")` found in the text.
type link struct {
	n     int
	raw   string
	label string
	dest  string
	// shut is where the `]` after the label stands, from the link's start
	shut int
	// spaced: its destination has blanks, it counts only where it is odd
	spaced bool
	// nested: a `[` stands inside, after its own. Mattermost may read a link there instead, so
	// a link left as written is read on from inside.
	nested bool
}

// rewrite is the link written out when it is odd, else as it stands.
func (l link) rewrite() string {
	if odd(l.label, l.dest) {
		return writtenOut(l.label, l.dest)
	}
	return l.raw
}

func isSpace(c rune) bool {
	switch {
	case c >= 9 && c <= 13, c >= 0x1c && c <= 0x20, c == 0x85, c == 0xa0, c == 0x1680,
		c >= 0x2000 && c <= 0x200a, c == 0x2028, c == 0x2029, c == 0x202f, c == 0x205f, c == 0x3000:
		return true
	}
	return false
}

// isWord is Python's \w: a letter, a number or an underscore.
func isWord(c rune) bool { return c == '_' || unicode.IsLetter(c) || unicode.IsNumber(c) }

// link finds the link at the cursor: `!?[label](`, a destination (in angle
// brackets, or up to a blank or `)`), an optional title in one of the three
// forms, `)`. A label may hold `\]`; where the text allows several ends of the
// label, the one the regular expression's backtracking finds first wins. It
// pairs backslashes from the left and tries a label's end before it reads on
// when it stands behind an even number of them, so: the first `]` behind an
// even number of backslashes (the first without one, if no other comes
// before) that makes a link, else the last behind an odd number.
func (c *cursor) link() (link, bool) {
	r, p := c.r, c.i
	if r[p] == '!' {
		p++
	}
	if p >= len(r) || r[p] != '[' || p > c.i && !image(r, p) {
		return link{}, false // an escaped `!` is text: the link starts at the `[`
	}
	ls := p + 1
	end := c.labelEnd(ls)
	if end < 0 {
		return link{}, false
	}
	d := c.destination(end + 1)
	label := string(r[ls:end])
	if c.badges[ls-1] {
		label = ""
	}
	return link{n: d.end - c.i, raw: string(r[c.i:d.end]), label: label, dest: string(r[d.from:d.to]), shut: end - c.i, spaced: d.spaced, nested: slices.Contains(r[ls:d.end], '[')}, true
}

// destination reads what follows a label's `]` at p: `(`, blanks, the
// destination, an optional title, blanks, `)`. It gives the end of the link and
// the destination without angle brackets.
func (c *cursor) destination(p int) dest {
	if d, ok := c.seen[p]; ok {
		return d
	}
	d := c.readDest(p)
	if !d.ok {
		d = c.spacedDest(p)
	}
	if d.ok && c.following(c.fences, p) < d.end {
		// a code block ends the paragraph: Mattermost reads no link across it
		d = dest{}
	}
	c.seen[p] = d
	return d
}

func (c *cursor) readDest(p int) dest {
	r := c.r
	if p >= len(r) || r[p] != '(' {
		return dest{}
	}
	p = skipSpace(r, p+1)
	if d := c.angleDest(p); d.ok {
		return d
	}
	end, k, ok := c.plainDest(p)
	from, to := p, k
	if ok && angled(r[p:k]) {
		// links.py's _dest drops the angle brackets only as a pair
		from, to = p+1, k-1
	}
	return dest{end: end, from: from, to: to, ok: ok}
}

// spacedDest reads a destination the other readings miss, as the webapp does: all up to the
// `)` that pairs with the `(` at p, escaped or not, blanks in it.
func (c *cursor) spacedDest(p int) dest {
	shut, ok := c.around[p]
	if !ok {
		return dest{}
	}
	r := c.r
	a, b := skipSpace(r, p+1), shut
	for b > a && isSpace(r[b-1]) {
		b--
	}
	if a < b && r[a] == '<' {
		a++
	}
	if b > a && r[b-1] == '>' {
		b--
	}
	for b > a && isSpace(r[b-1]) {
		b--
	}
	if !c.counts(a, b) {
		return dest{}
	}
	return dest{end: shut + 1, from: a, to: b, ok: true, spaced: true}
}

// counts: the destination from a to b is one a browser may go to: with no `:/\?#` before a
// plain space in it, and no `user@`, the space is in the host's name.
func (c *cursor) counts(a, b int) bool {
	blank := c.following(c.gaps, a)
	if blank >= b || c.r[blank] != ' ' || c.following(c.ats, a) < b {
		return true
	}
	return c.following(c.past, a) < blank
}

// angled: a destination written in angle brackets.
func angled(d []rune) bool { return len(d) >= 2 && d[0] == '<' && d[len(d)-1] == '>' }

// angleDest reads `<…>` at p (no angle bracket or line break inside) and what
// closes the link after it.
func (c *cursor) angleDest(p int) dest {
	r := c.r
	if p >= len(r) || r[p] != '<' {
		return dest{}
	}
	k := c.angle[p+1]
	if k >= len(r) || r[k] != '>' {
		return dest{}
	}
	end, ok := c.closing(k + 1)
	return dest{end: end, from: p + 1, to: k, ok: ok}
}

// skipSpace passes the blanks from p, and the marks of a quote at the start of a line:
// Mattermost takes them off before it reads a link.
func skipSpace(r []rune, p int) int {
	return skip(r, p, isSpace)
}

// skip is skipSpace for the blanks blank names.
func skip(r []rune, p int, blank func(rune) bool) int {
	for atLine := false; p < len(r) && (blank(r[p]) || atLine && r[p] == '>'); p++ {
		atLine = atLine || r[p] == '\n'
	}
	return p
}

// patternClose is close as the pattern of links.py reads it.
func (c *cursor) patternClose(p int) (int, bool) {
	r := c.r
	k := c.skipped(c.spaces, p, isSpace)
	if k > p {
		if t := title(r, k); t > k {
			if e := c.skipped(c.spaces, t, isSpace); e < len(r) && r[e] == ')' {
				return e + 1, true
			}
		}
	}
	if k < len(r) && r[k] == ')' {
		return k + 1, true
	}
	return 0, false
}

// title is the end of a title at p, "…", '…' or (…) without a line break (and
// for the last, without a parenthesis); p when there is none. It stops at the
// next quote of its kind, so the titles of a text together cost one pass per kind.
func title(r []rune, p int) int {
	if p >= len(r) {
		return p
	}
	var shut rune
	switch r[p] {
	case '"', '\'':
		shut = r[p]
	case '(':
		shut = ')'
	default:
		return p
	}
	for k := p + 1; k < len(r); k++ {
		switch {
		case r[k] == shut:
			return k + 1
		case r[k] == '\n', r[p] == '(' && r[k] == '(':
			return p
		}
	}
	return p
}

// labelEnd is where the label that starts at ls ends in a link, -1 for none. The
// `]` that pairs with its `[` wins, whatever the label holds (a link left as written
// is read on from inside); where it makes no link, the ends a pattern would try, for
// a label without a `[` of its own.
func (c *cursor) labelEnd(ls int) int {
	if pair, ok := c.pairs[ls-1]; ok && c.destination(pair+1).ok {
		return pair
	}
	end := c.patternEnd(ls)
	if k := sort.SearchInts(c.opens, ls); k < len(c.opens) && c.opens[k] < end {
		return -1
	}
	return end
}

// endsLink: a `]` stands at p and a link's `(…)` after it.
func (c *cursor) endsLink(p int) bool {
	return p < len(c.r) && c.r[p] == ']' && c.destination(p+1).ok
}

// patternEnd is the label end the regular expression's backtracking finds.
func (c *cursor) patternEnd(ls int) int {
	stop := c.next[ls]
	if k := sort.SearchInts(c.okEven, ls); k < len(c.okEven) && c.okEven[k] < stop {
		return c.okEven[k]
	}
	if c.endsLink(stop) {
		return stop
	}
	if k := sort.SearchInts(c.okOdd, stop) - 1; k >= 0 && c.okOdd[k] >= ls {
		return c.okOdd[k]
	}
	return -1
}

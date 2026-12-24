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
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Guard is a text with every odd link written out, as links.send does for a
// post without permalinks.
func Guard(text string) string {
	text = Spaced(text)
	out := guardOnce(text)
	if out != text {
		// a label written out can start a definition or a link of its own
		out = guardOnce(out)
	}
	return out
}

func guardOnce(text string) string {
	r := []rune(refs(text))
	return scan(r, func(c *cursor) (int, string) { return c.token() })
}

// cursor is a text being scanned: its runes and, for each position, where the
// scans that look ahead stop, so that no scan runs to the end of the text again
// for every `[` (a hostile text of `[a](` repeated would take quadratic time).
type cursor struct {
	r []rune
	i int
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
	// pairs is the `]` that pairs with each `[`, links those `]` that end a
	// link's label and open the `[` of an escape aside, both in order
	pairs        map[int]int
	links, opens []int
	// inner is where a `](` stands
	inner []int
}

// dest is what follows a label's `]`: where the link ends, the destination as
// the range [from, to) of the runes, and whether it is a link at all.
type dest struct {
	end, from, to int
	ok            bool
}

func newCursor(r []rune) *cursor {
	n := len(r)
	c := &cursor{r: r, next: make([]int, n+1), blank: make([]int, n+1), angle: make([]int, n+1), seen: map[int]dest{}}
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
	c.opens, c.inner = opens(c.r), inner(c.r)
	c.escapes()
	c.pairs = pairs(c.r)
	for _, j := range c.pairs {
		if c.destination(j + 1).ok {
			c.links = append(c.links, j)
		}
	}
	sort.Ints(c.links)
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

// inner is where a `](` stands.
func inner(r []rune) []int {
	var out []int
	for i := 0; i+1 < len(r); i++ {
		if r[i] == ']' && r[i+1] == '(' {
			out = append(out, i)
		}
	}
	return out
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
		if r[i] != ' ' && r[i] != '\t' && r[i] != '\r' {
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

// token is the one pass of _TOKEN, post ids aside (they change nothing without a
// post URL): a link, code to leave alone, a bare URL.
func (c *cursor) token() (int, string) {
	if to, ok := c.code[c.i]; ok {
		return to - c.i, string(c.r[c.i:to])
	}
	switch c.r[c.i] {
	case '!', '[':
		if l, ok := c.link(); ok {
			return l.n, l.rewrite()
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
	if p >= len(r) || r[p] != '[' {
		return link{}, false
	}
	ls := p + 1
	end := c.labelEnd(ls)
	if end < 0 {
		return link{}, false
	}
	d := c.destination(end + 1)
	return link{n: d.end - c.i, raw: string(r[c.i:d.end]), label: string(r[ls:end]), dest: string(r[d.from:d.to])}, true
}

// destination reads what follows a label's `]` at p: `(`, blanks, the
// destination, an optional title, blanks, `)`. It gives the end of the link and
// the destination without angle brackets.
func (c *cursor) destination(p int) dest {
	if d, ok := c.seen[p]; ok {
		return d
	}
	d := c.readDest(p)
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
	k := c.blank[p]
	// a `(` left open before a link: Mattermost reads on, and the link inside is the link
	if k == p || c.opensLink(p, k) {
		return dest{}
	}
	end, ok := closing(r, k)
	from, to := p, k
	if k-p >= 2 && r[p] == '<' && r[k-1] == '>' {
		// links.py's _dest drops the angle brackets only as a pair
		from, to = p+1, k-1
	}
	return dest{end: end, from: from, to: to, ok: ok}
}

// opensLink: a `[` in the range [p, k) with a `](` after it: the `(` of a destination
// there stays open, so Mattermost reads on, and the link inside is the link.
func (c *cursor) opensLink(p, k int) bool {
	i := sort.SearchInts(c.opens, p)
	if i == len(c.opens) {
		return false
	}
	j := sort.SearchInts(c.inner, c.opens[i])
	return j < len(c.inner) && c.inner[j] < k-1
}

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
	end, ok := closing(r, k+1)
	return dest{end: end, from: p + 1, to: k, ok: ok}
}

func skipSpace(r []rune, p int) int {
	for p < len(r) && isSpace(r[p]) {
		p++
	}
	return p
}

// closing reads an optional title and the `)` after a destination.
func closing(r []rune, p int) (int, bool) {
	k := skipSpace(r, p)
	if k > p {
		if t := title(r, k); t > k {
			if e := skipSpace(r, t); e < len(r) && r[e] == ')' {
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
// `]` that pairs with its `[` wins, unless the label holds a link itself (that one
// is judged instead); where it makes no link, the ends a pattern would try, for a
// label without a `[` of its own.
func (c *cursor) labelEnd(ls int) int {
	if pair, ok := c.pairs[ls-1]; ok && c.destination(pair+1).ok {
		if c.links[sort.SearchInts(c.links, ls)] < pair {
			return -1
		}
		return pair
	}
	end := c.patternEnd(ls)
	if k := sort.SearchInts(c.opens, ls); k < len(c.opens) && c.opens[k] < end {
		return -1
	}
	return end
}

// patternEnd is the label end the regular expression's backtracking finds.
func (c *cursor) patternEnd(ls int) int {
	r, stop := c.r, c.next[ls]
	if k := sort.SearchInts(c.okEven, ls); k < len(c.okEven) && c.okEven[k] < stop {
		return c.okEven[k]
	}
	if stop < len(r) && r[stop] == ']' && c.destination(stop+1).ok {
		return stop
	}
	if k := sort.SearchInts(c.okOdd, stop) - 1; k >= 0 && c.okOdd[k] >= ls {
		return c.okOdd[k]
	}
	return -1
}

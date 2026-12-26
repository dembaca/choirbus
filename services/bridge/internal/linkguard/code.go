package linkguard

// What of a text is code beyond doubt (RT-6.11 step 13, #1562), the bridge's copy of
// mcp/src/choirbus/mdcode.py: the mention and link guards leave only unambiguous code as
// written; whatever Mattermost might read as text is guarded. tests/vectors/mentions.json
// holds both sides to it. Mattermost has two parsers, the server's (mentions) and the
// webapp's, `marked` (what people see, links included): code is what both read as code.

import (
	"html"
	"regexp"
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Range is code from byte From up to To.
type Range struct{ From, To int }

var (
	lineRE = regexp.MustCompile(`[^\r\n]*(?:\r\n|\r|\n)?`)
	// a fence line: no backtick may follow the run; indent and run
	openRE = regexp.MustCompile("^([ \t]*)(`{3,}|~{3,})[^`]*$")
	// a fence right after a list marker: its block lives in the list item
	inItemRE = regexp.MustCompile("^[ \t]*(?:(?:[-+*]|\\d{1,9}[.)])[ \t]+)+(?:`{3,}|~{3,})[^`]*$")
	itemRE   = regexp.MustCompile(`^ {0,3}(?:[-+*]|(\d{1,9})[.)]) {1,4}`)
	// the same as the webapp reads a line (flat): a fence, a quote, a list item, an HTML block
	webOpenRE  = regexp.MustCompile("^ {0,3}(?:`{3,}|~{3,})[^`~]*$")
	webQuoteRE = regexp.MustCompile(`^ *(?:(?:[-+*]|\d+\.) +)*>`)
	markerRE   = regexp.MustCompile(`^( *)(?:[-+*]|\d+\.) `)
	htmlRE     = regexp.MustCompile(`^ *(?:(?:[-+*]|\d+\.|>) *)*<(!--|\w+)`)
	// a line that may be a definition: it ends a list for the webapp
	definesRE = regexp.MustCompile(`^[ \t\x{a0}]*\[(?:[^\]]*$|.*?\]:)`)
	// what may take a later backtick: a link, a `<…>` form, an address
	takesRE = regexp.MustCompile(`(?i)^(?:://|www\d{0,3}\.|<(?:[^ ]|$)|\][(\[])`)
)

// the tags that start no HTML block for the webapp
var inlineTags = func() map[string]bool {
	tags := map[string]bool{}
	for _, tag := range strings.Fields("a em strong small s cite q dfn abbr data time code var samp " +
		"kbd sub sup i b u mark ruby rt rp bdi bdo span br wbr ins del img") {
		tags[tag] = true
	}
	return tags
}()

// webOdd: the webapp takes U+2424 as a line break and drops U+FFFC, the server neither:
// nothing from such a line on is beyond doubt
const webOdd = "\u2424\ufffc"

type codeScan struct {
	text   string
	starts []int
	lines  []string
	// piped: the lines with a `|`, looked for once: a line has many spans
	piped []bool
	out   []Range
	// noFence: a fence line was in doubt, no later one is trusted; inItem: a list item
	// holds a fence, no indented one until the item ends; tainted: the paragraph holds
	// what may take a backtick
	noFence, inItem, tainted bool
	// open: the emphasis and strikethrough the paragraph has open
	open map[string]bool
	// what may hold a later fence for the webapp: a quote; a list, by its markers' indent
	quoted bool
	marker int
	// raw: an HTML block may run from here on, over empty lines too
	raw bool
	// bracket: the next `]` found, each looked for once
	bracket int
	// items: by where a list item's text starts, its last line and the least indent
	// after it; noted: the lines it holds
	items map[int]itemSeen
	noted int
}

type itemSeen struct{ line, low int }

// CodeRanges is the code of a text, in order, none overlapping.
func CodeRanges(text string) []Range {
	s := &codeScan{text: text, items: map[int]itemSeen{}, open: map[string]bool{}, marker: -1, bracket: -1}
	for _, m := range lineRE.FindAllStringIndex(text, -1) {
		if m[1] > m[0] {
			s.starts = append(s.starts, m[0])
			s.lines = append(s.lines, strings.TrimRight(text[m[0]:m[1]], "\r\n"))
			s.piped = append(s.piped, strings.Contains(text[m[0]:m[1]], "|"))
		}
	}
	for i := 0; i < len(s.lines); {
		i = s.line(i)
	}
	return s.out
}

func blankLine(line string) bool { return strings.Trim(line, " \t") == "" }

func indentOf(line string) int {
	head := line[:len(line)-len(strings.TrimLeft(line, " \t"))]
	return len(head) + 3*strings.Count(head, "\t")
}

var flatBlanks = strings.NewReplacer("\u00a0", " ", "\t", "    ")

// flat is a line as the webapp reads its blanks.
func flat(line string) string { return flatBlanks.Replace(line) }

// closes: line closes the fence run for both parsers or for neither (shut); sure is false
// where they differ.
func closes(line, run string) (shut, sure bool) {
	shut = serverCloses(line, run)
	sure = shut == webCloses(line, run) && !strings.ContainsAny(line, webOdd)
	return shut && sure, sure
}

func serverCloses(line, run string) bool {
	rest, ok := strings.CutPrefix(strings.TrimLeft(line, " \t"), run)
	return ok && indentOf(line) <= 3 && strings.Trim(strings.TrimSpace(rest), run[:1]) == ""
}

func webCloses(line, run string) bool {
	f := flat(line)
	bare := strings.TrimLeft(f, " ")
	rest, ok := strings.CutPrefix(bare, run)
	return ok && len(f)-len(bare) <= 3 && strings.Trim(strings.TrimLeft(rest, "`~"), " ") == ""
}

// opensHTML: the line may open an HTML block, which takes fence lines for the webapp.
func opensHTML(f string) bool {
	m := htmlRE.FindStringSubmatch(f)
	return m != nil && !inlineTags[m[1]] && !strings.HasPrefix(f[len(m[0]):], ":/")
}

func (s *codeScan) line(i int) int {
	line := s.lines[i]
	if blankLine(line) {
		// the webapp goes on with a paragraph over a line of blanks
		s.tainted = s.raw || s.tainted && line != ""
		if line == "" {
			clear(s.open)
		}
		return i + 1
	}
	if line[0] != ' ' && line[0] != '\t' {
		s.inItem = false
	}
	s.held(i, flat(line))
	if last, ok := s.opened(i); ok {
		return s.fence(i, last)
	}
	s.spans(i)
	return i + 1
}

// held notes what line i opens that may hold a later fence for the webapp.
func (s *codeScan) held(i int, f string) {
	if s.freed(i, f) {
		s.quoted, s.marker = false, -1
	}
	s.quoted = s.quoted || webQuoteRE.MatchString(f)
	if m := markerRE.FindStringSubmatch(f); m != nil {
		s.marker = max(s.marker, len(m[1]))
	}
	if opensHTML(f) || strings.ContainsAny(f, webOdd) {
		s.raw, s.tainted = true, true
	}
	if s.raw || s.longLabel(i, f) {
		s.noFence = true
	}
}

// freed: line i follows an empty line and starts with no blank, so no quote or list holds it.
func (s *codeScan) freed(i int, f string) bool {
	return i > 0 && s.lines[i-1] == "" && !strings.HasPrefix(f, " ")
}

// longLabel: a definition whose label runs over lines, which takes them for the webapp.
func (s *codeScan) longLabel(i int, f string) bool {
	if !strings.HasPrefix(strings.TrimLeft(f, " "), "[") || strings.Contains(f, "]") {
		return false
	}
	if s.bracket < s.starts[i] {
		s.bracket = len(s.text)
		if found := strings.IndexByte(s.text[s.starts[i]:], ']'); found >= 0 {
			s.bracket = s.starts[i] + found
		}
	}
	return strings.HasPrefix(s.text[s.bracket:], "]:")
}

// disputed: the parsers may not both start a block at the fence line i.
func (s *codeScan) disputed(i int, head, info string) bool {
	if strings.Contains(info, "~") || s.quoted || len(head) <= s.marker {
		return true
	}
	return i > 0 && s.piped[i] && s.piped[i-1] // a table's row
}

// opened is the closing line of a fence that opens on line i, false where none does. It
// notes a fence line in doubt and a fence behind a list marker.
func (s *codeScan) opened(i int) (int, bool) {
	line := s.lines[i]
	m := openRE.FindStringSubmatch(line)
	s.doubt(line, m != nil)
	if m == nil || s.noFence {
		s.inItem = s.inItem || m == nil && inItemRE.MatchString(line)
		return 0, false
	}
	if s.disputed(i, m[1], line[len(m[1])+len(m[2]):]) {
		s.noFence = true
		return 0, false
	}
	last, ok := s.closing(i, m[1], m[2])
	// closing sets noFence too, where the fence ends before a disputed line
	s.noFence = s.noFence || !ok
	return last, ok
}

// doubt notes a line that opens a fence for the webapp alone.
func (s *codeScan) doubt(line string, opens bool) {
	s.noFence = s.noFence || !opens && webOpenRE.MatchString(flat(line))
}

func (s *codeScan) fence(first, last int) int {
	end := s.starts[last] + len(s.lines[last])
	s.out = append(s.out, Range{s.starts[first], end})
	s.tainted = false
	clear(s.open)
	return last + 1
}

// closing is the last line of the fence that opens on line i: its closing one, or for a
// fence at line start the one before a line that closes it for one parser only; false where
// the fence is in doubt, one that the webapp finds unclosed too.
func (s *codeScan) closing(i int, head, run string) (int, bool) {
	if head != "" {
		return s.indented(i, head, run)
	}
	for j := i + 1; j < len(s.lines); j++ {
		shut, sure := closes(s.lines[j], run)
		if !sure {
			s.noFence = true
			return j - 1, slices.ContainsFunc(s.lines[j:], func(line string) bool { return webCloses(line, run) })
		}
		if shut {
			return j, true
		}
	}
	return 0, false
}

func (s *codeScan) indented(i int, head, run string) (int, bool) {
	width := len(head)
	if s.inDoubt(i, head) {
		return 0, false
	}
	for j := i + 1; j < len(s.lines); j++ {
		if s.breaksOff(s.lines[j]) {
			return 0, false
		}
		if blankLine(s.lines[j]) {
			continue
		}
		at := indentOf(s.lines[j])
		if at < width {
			return 0, false
		}
		if at > width+3 {
			continue
		}
		if shut, sure := closes(strings.TrimLeft(s.lines[j], " \t"), run); shut || !sure {
			return j, shut && at == width
		}
	}
	return 0, false
}

// breaksOff: the line may end an indented fence for the webapp alone.
func (s *codeScan) breaksOff(line string) bool {
	return strings.ContainsAny(line, webOdd) || s.marker >= 0 && definesRE.MatchString(line)
}

// inDoubt: an indented fence on line i that is not trusted whatever follows.
func (s *codeScan) inDoubt(i int, head string) bool {
	if s.inItem || strings.Contains(head, "\t") {
		return true
	}
	return len(head) > 3 && !s.itemHolds(i, len(head))
}

// itemHolds: a list item above holds line i, its text at most three spaces left of width.
func (s *codeScan) itemHolds(i, width int) bool {
	s.note(i)
	at, near := 0, itemSeen{line: -1}
	for text, seen := range s.items {
		if text <= width && seen.line > near.line {
			at, near = text, seen
		}
	}
	return near.line >= 0 && width-at <= 3 && min(near.low, width) >= at
}

// note takes the lines before upto into items, each once: a walk back from every fence
// would read a long list again and again.
func (s *codeScan) note(upto int) {
	for ; s.noted < upto; s.noted++ {
		line := s.lines[s.noted]
		if blankLine(line) {
			continue
		}
		indent := indentOf(line)
		for text, seen := range s.items {
			s.items[text] = itemSeen{seen.line, min(seen.low, indent)}
		}
		if text := s.itemText(s.noted); text > 0 {
			s.items[text] = itemSeen{s.noted, 1 << 30}
		}
	}
}

// itemText is where the text of the list item on line j starts, 0 where none starts there.
// "2." does not interrupt a paragraph, so it may be one of its lines.
func (s *codeScan) itemText(j int) int {
	line := s.lines[j]
	m := itemRE.FindStringSubmatch(line)
	if m == nil || blankAt(line, len(m[0])) {
		return 0
	}
	if s.inParagraph(j) && !interrupts(m[1]) {
		return 0
	}
	return len(m[0])
}

// interrupts: a list item of this number may start right after a paragraph.
func interrupts(number string) bool {
	switch number {
	case "", "1":
		return true
	}
	return false
}

// inParagraph: line j follows a line that is not blank.
func (s *codeScan) inParagraph(j int) bool { return j > 0 && !blankLine(s.lines[j-1]) }

// blankAt: line has nothing, a space or a tab at i.
func blankAt(line string, i int) bool { return i >= len(line) || line[i] == ' ' || line[i] == '\t' }

const escapable = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"

func (s *codeScan) spans(i int) {
	line := s.lines[i]
	url := false // what may start a URL, which takes a backtick, up to here
	for j := 0; j < len(line); {
		switch {
		case escapes(line, j):
			// `\<` is no escape for the webapp
			s.tainted = s.tainted || line[j+1] == '`' || takes(line, j+1)
			url = url || startsURL(line[j+1])
			j += 2
		case line[j] == '`':
			s.tainted = s.tainted || url
			j, url = s.span(i, j), false
		case isDelimiter(line[j]):
			j = s.emphasis(line, j)
		default:
			s.tainted = s.tainted || takes(line, j)
			url = inWord(line[j], url)
			j++
		}
	}
}

// takes: what may take a later backtick starts at j.
func takes(line string, j int) bool { return takesRE.MatchString(line[j:min(j+8, len(line))]) }

func startsURL(c byte) bool { return c == ':' || c == '/' }

// inWord: whether the word that goes on with c may have started a URL; a blank ends it.
func inWord(c byte, url bool) bool {
	if c == ' ' || c == '\t' {
		return false
	}
	return url || startsURL(c)
}

// isDelimiter: what may stand around words to emphasise or strike them: the webapp pairs
// it before it reads code, so a pair may close over a backtick.
func isDelimiter(c byte) bool { return c == '*' || c == '_' || c == '~' }

// delimiterRun is a run of one of these marks: where it ends, what it counts as (one or two
// of the mark), and whether it may open and close.
type delimiterRun struct {
	end           int
	keys          []string
	opens, closes bool
}

// delimiter reads the run at i. `_` does neither inside a word; a single `~` is text.
func delimiter(line string, i int) delimiterRun {
	mark, end := line[i], i+1
	for end < len(line) && line[end] == mark {
		end++
	}
	before, after := ' ', ' '
	if i > 0 {
		before, _ = utf8.DecodeLastRuneInString(line[:i])
	}
	if end < len(line) {
		after, _ = utf8.DecodeRuneInString(line[end:])
	}
	run := delimiterRun{end: end,
		opens:  !isSpace(after) && (mark != '_' || !isAlnum(before)),
		closes: !isSpace(before) && (mark != '_' || !isAlnum(after))}
	if end-i == 1 && mark != '~' {
		run.keys = []string{line[i:end]}
	}
	if end-i == 2 || end-i > 2 {
		run.keys = []string{line[i : i+2]}
		if end-i > 2 && mark != '~' {
			run.keys = append(run.keys, line[i:i+1])
		}
	}
	return run
}

func isAlnum(c rune) bool { return unicode.IsLetter(c) || unicode.IsNumber(c) }

// emphasis notes what the run at j outside code opens or closes; where it ends.
func (s *codeScan) emphasis(line string, j int) int {
	run := delimiter(line, j)
	for _, key := range run.keys {
		if run.closes && s.open[key] {
			delete(s.open, key)
		} else if run.opens {
			s.open[key] = true
		}
	}
	return run.end
}

// swallowed: what the paragraph has open closes between j and shut, inside what would be a
// code span: it takes the span's opening backtick.
func (s *codeScan) swallowed(line string, j, shut int) bool {
	for len(s.open) > 0 && j < shut {
		if !isDelimiter(line[j]) {
			j++
			continue
		}
		run := delimiter(line, j)
		if run.closes && slices.ContainsFunc(run.keys, func(key string) bool { return s.open[key] }) {
			return true
		}
		j = run.end
	}
	return false
}

// celled: a table's row, which the webapp splits at each `|`, may hold the span of line i.
func (s *codeScan) celled(i int, span string) bool {
	if !strings.Contains(span, "|") {
		return false
	}
	return i > 0 && s.piped[i-1] || i+1 < len(s.piped) && s.piped[i+1]
}

// escapes: the backslash at i takes the byte after it.
func escapes(text string, i int) bool {
	return text[i] == '\\' && i+1 < len(text) && strings.IndexByte(escapable, text[i+1]) >= 0
}

func ticks(line string, j int) int { return len(line) - j - len(strings.TrimLeft(line[j:], "`")) }

// span reads the backtick run at j of line i: a span where a run as long closes it on the
// line, else a leftover.
func (s *codeScan) span(i, j int) int {
	start, line := s.starts[i], s.lines[i]
	n := ticks(line, j)
	if !s.tainted {
		if end := closingRun(line, j+n, n); end > 0 && !s.celled(i, line[j:end]) && !s.swallowed(line, j+n, end-n) {
			s.out = append(s.out, Range{start + j, start + end})
			return end
		}
	}
	s.tainted = true
	return j + n
}

// closingRun is where the first run of n backticks from k on ends, 0 where none stands.
func closingRun(line string, k, n int) int {
	for k < len(line) {
		if line[k] != '`' {
			k++
			continue
		}
		m := ticks(line, k)
		if m == n {
			return k + m
		}
		k += m
	}
	return 0
}

var referenceRE = regexp.MustCompile(`^&(?:#[0-9]{1,8}|#[xX][0-9a-fA-F]{1,8}|[a-zA-Z][a-zA-Z0-9]{0,31});`)

// Reference is the character reference `&…;` a text starts with, as Mattermost reads it: its
// length and what it stands for; 0 where none starts there.
func Reference(text string) (int, string) {
	if !strings.HasPrefix(text, "&") {
		return 0, ""
	}
	ref := referenceRE.FindString(text)
	read := html.UnescapeString(ref)
	if !stands(ref, read) {
		return 0, ""
	}
	return len(ref), read
}

// stands: ref is a reference that read stands for as a whole.
func stands(ref, read string) bool {
	switch {
	case ref == "", read == ref, onlyPrefix(ref, read):
		return false
	}
	return true
}

// onlyPrefix: UnescapeString also reads a name's prefix (`&ampx;`), which Mattermost
// does not: the rest of the name and its `;` stay.
func onlyPrefix(ref, read string) bool {
	return len(read) > 1 && strings.HasSuffix(read, ";") && ref != "&semi;"
}

var cuts = strings.NewReplacer("\v", " ", "\f", " ")

// Spaced is a text without what makes Mattermost cut a paragraph short: it cuts one that
// starts with a vertical tab or form feed at its end, which joins lines. The guards make
// each a space first.
// A bare carriage return ends a line for Mattermost: it becomes a line break.
func Spaced(text string) string {
	text = cuts.Replace(text)
	if !strings.ContainsRune(text, '\r') {
		return text
	}
	b := []byte(text)
	for i := range b {
		if bareReturn(b, i) {
			b[i] = '\n'
		}
	}
	return string(b)
}

// bareReturn: a carriage return without a line feed stands at i.
func bareReturn(b []byte, i int) bool {
	return b[i] == '\r' && (i+1 == len(b) || b[i+1] != '\n')
}

// Unescape is a text with its references and escapes read.
func Unescape(text string) string {
	var b strings.Builder
	for i := 0; i < len(text); {
		if escapes(text, i) {
			b.WriteByte(text[i+1])
			i += 2
			continue
		}
		if n, read := Reference(text[i:]); n > 0 {
			b.WriteString(read)
			i += n
			continue
		}
		b.WriteByte(text[i])
		i++
	}
	return b.String()
}

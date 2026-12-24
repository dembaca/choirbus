package linkguard

// What of a text is code beyond doubt (RT-6.11 step 13, #1562), the bridge's copy of
// mcp/src/choirbus/mdcode.py: the mention and link guards leave only unambiguous code as
// written; whatever Mattermost might read as text is guarded. tests/vectors/mentions.json
// holds both sides to it.

import (
	"html"
	"regexp"
	"strings"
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
	// what may take a later backtick: a link, a `<…>` form, an address
	takesRE = regexp.MustCompile(`(?i)^(?:://|www\d{0,3}\.|<[^\s\p{Z}]|\][(\[])`)
)

type codeScan struct {
	text   string
	starts []int
	lines  []string
	out    []Range
	// noFence: a fence line was in doubt, no later one is trusted; inItem: a list item
	// holds a fence, no indented one until the item ends; tainted: the paragraph holds
	// what may take a backtick
	noFence, inItem, tainted bool
}

// CodeRanges is the code of a text, in order, none overlapping.
func CodeRanges(text string) []Range {
	s := &codeScan{text: text}
	for _, m := range lineRE.FindAllStringIndex(text, -1) {
		if m[1] > m[0] {
			s.starts = append(s.starts, m[0])
			s.lines = append(s.lines, strings.TrimRight(text[m[0]:m[1]], "\r\n"))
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

// closes: line, its indent cut, closes the fence run as Mattermost reads it.
func closes(line, run string) bool {
	rest, ok := strings.CutPrefix(line, run)
	return ok && strings.Trim(strings.TrimSpace(rest), run[:1]) == ""
}

func (s *codeScan) line(i int) int {
	line := s.lines[i]
	if blankLine(line) {
		s.tainted = false
		return i + 1
	}
	if line[0] != ' ' && line[0] != '\t' {
		s.inItem = false
	}
	if m := openRE.FindStringSubmatch(line); m != nil && !s.noFence {
		if last, ok := s.closing(i, m[1], m[2]); ok {
			return s.fence(i, last)
		}
		s.noFence = true
	} else if inItemRE.MatchString(line) {
		s.inItem = true
	}
	s.spans(s.starts[i], line)
	return i + 1
}

func (s *codeScan) fence(first, last int) int {
	end := len(s.text)
	if last < len(s.lines) {
		end = s.starts[last] + len(s.lines[last])
	}
	s.out = append(s.out, Range{s.starts[first], end})
	s.tainted = false
	return last + 1
}

// closing is the closing line of the fence that opens on line i, len(lines) for a fence at
// line start that none closes; false where an indented fence is in doubt.
func (s *codeScan) closing(i int, head, run string) (int, bool) {
	if head != "" {
		return s.indented(i, head, run)
	}
	for j := i + 1; j < len(s.lines); j++ {
		if indentOf(s.lines[j]) <= 3 && closes(strings.TrimLeft(s.lines[j], " \t"), run) {
			return j, true
		}
	}
	return len(s.lines), true
}

func (s *codeScan) indented(i int, head, run string) (int, bool) {
	width := len(head)
	if s.inItem || strings.Contains(head, "\t") || width > 3 && !s.itemHolds(i, width) {
		return 0, false
	}
	for j := i + 1; j < len(s.lines); j++ {
		if blankLine(s.lines[j]) {
			continue
		}
		at := indentOf(s.lines[j])
		if at < width {
			return 0, false
		}
		if at <= width+3 && closes(strings.TrimLeft(s.lines[j], " \t"), run) {
			return j, at == width
		}
	}
	return 0, false
}

// itemHolds: a list item above holds line i, its text at most three spaces left of width.
func (s *codeScan) itemHolds(i, width int) bool {
	low := width
	for j := i - 1; j >= 0; j-- {
		line := s.lines[j]
		if blankLine(line) {
			continue
		}
		if at := s.itemText(j); at > 0 && at <= width {
			return width-at <= 3 && low >= at
		}
		if low = min(low, indentOf(line)); low == 0 {
			return false
		}
	}
	return false
}

// itemText is where the text of the list item on line j starts, 0 where none starts there.
// "2." does not interrupt a paragraph, so it may be one of its lines.
func (s *codeScan) itemText(j int) int {
	line := s.lines[j]
	m := itemRE.FindStringSubmatch(line)
	if m == nil || len(m[0]) >= len(line) || line[len(m[0])] == ' ' || line[len(m[0])] == '\t' {
		return 0
	}
	if m[1] != "" && m[1] != "1" && j > 0 && !blankLine(s.lines[j-1]) {
		return 0
	}
	return len(m[0])
}

const escapable = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"

func (s *codeScan) spans(start int, line string) {
	for j := 0; j < len(line); {
		switch {
		case line[j] == '\\' && j+1 < len(line) && strings.IndexByte(escapable, line[j+1]) >= 0:
			s.tainted = s.tainted || line[j+1] == '`'
			j += 2
		case line[j] == '`':
			j = s.span(start, line, j)
		default:
			s.tainted = s.tainted || takesRE.MatchString(line[j:min(j+8, len(line))])
			j++
		}
	}
}

func ticks(line string, j int) int { return len(line) - j - len(strings.TrimLeft(line[j:], "`")) }

// span reads the backtick run at j: a span where a run as long closes it on the line, else
// a leftover.
func (s *codeScan) span(start int, line string, j int) int {
	n := ticks(line, j)
	if !s.tainted {
		for k := j + n; k < len(line); {
			if line[k] != '`' {
				k++
				continue
			}
			m := ticks(line, k)
			if m == n {
				s.out = append(s.out, Range{start + j, start + k + m})
				return k + m
			}
			k += m
		}
	}
	s.tainted = true
	return j + n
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
	// UnescapeString also reads a name's prefix (`&ampx;`), which Mattermost does not
	if ref == "" || read == ref || len(read) > 1 && strings.HasSuffix(read, ";") && ref != "&semi;" {
		return 0, ""
	}
	return len(ref), read
}

var cuts = strings.NewReplacer("\v", " ", "\f", " ")

// Spaced is a text without what makes Mattermost cut a paragraph short: it cuts one that
// starts with a vertical tab or form feed at its end, which joins lines. The guards make
// each a space first.
func Spaced(text string) string { return cuts.Replace(text) }

// Unescape is a text with its references and escapes read.
func Unescape(text string) string {
	var b strings.Builder
	for i := 0; i < len(text); {
		if text[i] == '\\' && i+1 < len(text) && strings.IndexByte(escapable, text[i+1]) >= 0 {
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

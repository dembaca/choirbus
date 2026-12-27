package linkguard

// Emphasis and strikethrough as the webapp pairs them, which it does before it reads code: at
// each opener, the first closer under the same conditions, inside whatever is open already
// (`marked`'s rules `strong`, `em` and `del`; a `_` opens only at the start of a word). The
// bridge's copy of mdcode.py's _Emphasis.

import (
	"slices"
	"sort"
	"strings"
	"unicode"
	"unicode/utf8"
)

// isDelimiter: what may stand around words to emphasise or strike them.
func isDelimiter(c byte) bool { return c == '*' || c == '_' || c == '~' }

// webBlank: what the webapp takes as a blank; no character counts as one.
func webBlank(c rune, size int) bool { return size == 0 || isSpace(c) || c == 0xfeff }

// underscorePunct is the punctuation a `_` may close before, `_` itself aside.
const underscorePunct = "!\"#$%&'()*+,-./:;<=>?@[^{|}~"

// closerKind is a closer: its mark, what may not stand before it (besides a blank), whether a
// blank may, and what may follow.
type closerKind struct {
	mark        string
	notBefore   string
	afterBlank  bool
	mayFollowed func(text string, end int) bool
}

func notMark(mark byte) func(string, int) bool {
	return func(text string, end int) bool { return end >= len(text) || text[end] != mark }
}

func afterUnderscore(text string, end int) bool {
	if end >= len(text) {
		return true
	}
	c, size := utf8.DecodeRuneInString(text[end:])
	return c != '_' && (webBlank(c, size) || strings.ContainsRune(underscorePunct, c))
}

var closerKinds = map[string]closerKind{
	"**":     {mark: "**", afterBlank: true, mayFollowed: notMark('*')},
	"__":     {mark: "__", afterBlank: true, mayFollowed: notMark('_')},
	"~~":     {mark: "~~", mayFollowed: func(string, int) bool { return true }},
	"_solid": {mark: "_", notBefore: "_", mayFollowed: afterUnderscore},
	"_any":   {mark: "_", mayFollowed: afterUnderscore},
	"*solid": {mark: "*", notBefore: "*", mayFollowed: notMark('*')},
	"*any":   {mark: "*", mayFollowed: notMark('*')},
}

// before: a closer of this kind stands at i, what follows aside.
func (k closerKind) before(text string, i int) bool {
	if i < 0 || !strings.HasPrefix(text[i:], k.mark) {
		return false
	}
	if k.afterBlank {
		return true
	}
	c, size := utf8.DecodeLastRuneInString(text[:i])
	return !webBlank(c, size) && !strings.ContainsRune(k.notBefore, c)
}

// emRule is a rule for an emphasis with one mark: the kind of its closer and what it refuses
// behind its opener.
type emRule struct{ kind, refused string }

var emRules = map[byte][]emRule{
	'*': {{"*solid", `"<`}, {"*any", `*"<`}},
	'_': {{"_solid", ""}, {"_any", "_"}},
}

var singleRefuses = map[byte]string{'*': `*"<`, '_': "_"}

type span struct{ start, end int }

// openMarks is what is open where the scan of a text has reached: a code span must end before
// the closer of the innermost one.
type openMarks struct {
	text string
	open []span // the closers, innermost last
	// skip: an opener or closer goes on up to here; token: where the last token ended
	skip, token int
	found       map[string][]int
	empty       []int // where the empty lines start
	emptyRead   bool
}

// reach leaves what has closed before i.
func (e *openMarks) reach(i int) {
	for len(e.open) > 0 && i >= e.open[len(e.open)-1].start {
		e.skip = e.open[len(e.open)-1].end
		e.token = e.skip
		e.open = e.open[:len(e.open)-1]
	}
}

// holds: a span that ends at end is inside all that is open.
func (e *openMarks) holds(end int) bool {
	return len(e.open) == 0 || end <= e.open[len(e.open)-1].start
}

// at notes what the mark at i, outside code, opens.
func (e *openMarks) at(i int) {
	e.reach(i)
	if i < e.skip {
		return
	}
	if closer, size := e.opened(i); size > 0 {
		e.open = append(e.open, closer)
		e.skip, e.token = i+size, i+size
	}
}

// bound is where what may close at i ends: the innermost closer, else the paragraph.
func (e *openMarks) bound(i int) int {
	if len(e.open) > 0 {
		return e.open[len(e.open)-1].start
	}
	if !e.emptyRead {
		e.emptyRead, e.empty = true, emptyLines(e.text)
	}
	if k := sort.SearchInts(e.empty, i+1); k < len(e.empty) {
		return e.empty[k]
	}
	return len(e.text)
}

// emptyLines is where the lines with nothing on them start.
func emptyLines(text string) []int {
	var out []int
	for i := 0; i < len(text); i++ {
		if (i == 0 || text[i-1] == '\n' || text[i-1] == '\r') &&
			(text[i] == '\r' || text[i] == '\n' && (i == 0 || text[i-1] != '\r')) {
			out = append(out, i)
		}
	}
	return out
}

// first is the first closer of a kind behind an opener at i and its first character. At the
// bound nothing follows, so what may follow is not asked there.
func (e *openMarks) first(name string, i int) (span, bool) {
	kind := closerKinds[name]
	positions, ok := e.found[name]
	if !ok {
		for p := range len(e.text) {
			if kind.before(e.text, p) && kind.mayFollowed(e.text, p+len(kind.mark)) {
				positions = append(positions, p)
			}
		}
		if e.found == nil {
			e.found = map[string][]int{}
		}
		e.found[name] = positions
	}
	size := len(kind.mark)
	low, last := e.contentEnd(i), e.bound(i)-size
	if k := sort.SearchInts(positions, low); k < len(positions) && positions[k] <= last {
		return span{positions[k], positions[k] + size}, true
	}
	if last >= low && kind.before(e.text, last) {
		return span{last, last + size}, true
	}
	return span{}, false
}

// contentEnd is the first place a closer may stand behind an opener at i: behind the opener's
// two bytes at most and one character of content.
func (e *openMarks) contentEnd(i int) int {
	p := i
	for range 3 {
		_, size := utf8.DecodeRuneInString(e.text[min(p, len(e.text)):])
		p += max(size, 1)
	}
	return p
}

// opened is the closer of what opens at i and the length of the opener, 0 for none.
func (e *openMarks) opened(i int) (span, int) {
	mark := e.text[i]
	if mark == '_' && e.inWord(i) {
		return span{}, 0
	}
	double := i+1 < len(e.text) && e.text[i+1] == mark
	if mark == '~' {
		return e.struck(i, double)
	}
	if double {
		if closer, ok := e.first(e.text[i:i+2], i); ok {
			return closer, 2
		}
	}
	if closer, ok := e.emphasised(i, mark); ok {
		return closer, 1
	}
	return span{}, 0
}

// inWord: a `_` behind a letter or digit is part of the word, where no token ended.
func (e *openMarks) inWord(i int) bool {
	if i == e.token || i == 0 {
		return false
	}
	c := e.text[i-1]
	return c == '_' || c < utf8.RuneSelf && (unicode.IsLetter(rune(c)) || unicode.IsDigit(rune(c)))
}

func (e *openMarks) struck(i int, double bool) (span, int) {
	if double {
		c, size := utf8.DecodeRuneInString(e.text[i+2:])
		if !webBlank(c, size) {
			if closer, ok := e.first("~~", i); ok {
				return closer, 2
			}
		}
	}
	return span{}, 0
}

// emphasised is the closer of an emphasis with one mark at i.
func (e *openMarks) emphasised(i int, mark byte) (span, bool) {
	first, size := utf8.DecodeRuneInString(e.text[i+1:])
	if webBlank(first, size) {
		return span{}, false
	}
	if closer, ok := e.single(i, mark, first, i+1+size); ok {
		return closer, true
	}
	for _, rule := range emRules[mark] {
		if !strings.ContainsRune(rule.refused, first) {
			if closer, ok := e.first(rule.kind, i); ok {
				return closer, true
			}
		}
	}
	return span{}, false
}

// single is the closer of an emphasis of one character, the one that stands at at.
func (e *openMarks) single(i int, mark byte, first rune, at int) (span, bool) {
	if slices.Contains([]rune(singleRefuses[mark]), first) || at >= len(e.text) || e.text[at] != mark {
		return span{}, false
	}
	end, bound := at+1, e.bound(i)
	if end > bound || end < bound && end < len(e.text) && e.text[end] == mark {
		return span{}, false
	}
	return span{at, end}, true
}

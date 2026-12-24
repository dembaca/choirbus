package linkguard

import (
	"regexp"
	"strings"
	"unicode/utf8"
)

// A badge: a link whose label is one image and nothing else, all on one line, its target
// written plainly (links.py _BADGE).
const (
	plainURL   = `[^ \t\r\n\f\v()<>\\]`
	plainTitle = `(?: "[^"\n\\]*")?`
	plainLabel = `[^\[\]\n\\]`
)

// badgeRE groups the image, its text, the link's URL or its ref.
var badgeRE = regexp.MustCompile(`\[[ \t]*(!\[(` + plainLabel + `*)\](?:\(` + plainURL + `*` + plainTitle + `\)|\[` + plainLabel + `*\])?)[ \t]*\]` +
	`(?:\((` + plainURL + `+)` + plainTitle + `\)|\[(` + plainLabel + `+)\])`)

// badges are the `[` of the images whose text needs no check against their own address:
// each is all there is in a link's label, and the link's target, written there or by a
// definition Mattermost takes for sure, has the host the text names (or the text names
// none). Any other image is judged like a link (links.py _badges).
// The second are the images a reference pass leaves for now: the link around each is odd.
func badges(r []rune) (out, later map[int]bool) {
	text := string(r)
	out, later = map[int]bool{}, map[int]bool{}
	for _, at := range badgeRE.FindAllStringSubmatchIndex(text, -1) {
		if at[0] > 0 && strings.IndexByte(" \t\r\n", text[at[0]-1]) < 0 {
			continue // a URL, a `!` or a `\` before it may take the `[` as text
		}
		image := utf8.RuneCountInString(text[:at[2]]) + 1
		m := submatches(text, at)
		exempt, after := judgeBadge(r, m)
		if exempt {
			out[image] = true
		}
		if after {
			later[image] = true
		}
	}
	return out, later
}

// judgeBadge: whether the image of a badge needs no check of its own, and whether it gets
// one only after the link around it is written out.
func judgeBadge(r []rune, m []string) (exempt, after bool) {
	image, shown, url, ref := m[1], m[2], m[3], m[4]
	urls := []string{url}
	if url == "" {
		urls = sureURLs(r, label(ref))
	}
	if len(urls) > 0 && !misnamed(shown, urls) {
		return true, false
	}
	return false, url != "" && odd(image, url)
}

// misnamed: shown names a host that one of the URLs is not on; a file name in a path
// counts for nothing.
func misnamed(shown string, urls []string) bool {
	for _, url := range urls {
		url = target(url)
		if _, err := split(url); err != nil || oddShown(shown, url, "") {
			return true
		}
	}
	return false
}

// defines: the definition whose `[` stands at at is one of ref, and no indented code.
func defines(r []rune, at int, ref string) bool {
	m := labelAtRE.FindStringSubmatch(string(r[at:]))
	return m != nil && label(m[1]) == ref && indented(r, at) < 4
}

// indented is what stands before at on its line: 4 for more than three spaces or
// anything but spaces.
func indented(r []rune, at int) int {
	n := 0
	for i := at - 1; i >= 0 && r[i] != '\n'; i-- {
		if r[i] != ' ' {
			return 4
		}
		n++
	}
	return n
}

// sureURLs are the URLs of ref, where a definition of it stands that Mattermost takes for
// sure.
func sureURLs(r []rune, ref string) []string {
	text := string(r)
	defs, lines := definitions(text)
	many := map[string]int{}
	for k := range lines {
		many[k] = 2
	}
	for at := range definitionLines(r, many) {
		if defines(r, at, ref) {
			return defs[ref]
		}
	}
	return nil
}

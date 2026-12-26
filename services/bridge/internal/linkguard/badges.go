package linkguard

import (
	"regexp"
	"slices"
	"strings"
	"sync"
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
	sure := sync.OnceValue(func() map[string]targets { return sureTargets(r) })
	runes, counted := 0, 0
	for _, at := range badgeRE.FindAllStringSubmatchIndex(text, -1) {
		if at[0] > 0 && strings.IndexByte(" \t\r\n", text[at[0]-1]) < 0 {
			continue // a URL, a `!` or a `\` before it may take the `[` as text
		}
		runes, counted = runes+utf8.RuneCountInString(text[counted:at[2]]), at[2]
		image := runes + 1
		m := submatches(text, at)
		exempt, after := judgeBadge(m, sure)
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
func judgeBadge(m []string, sure func() map[string]targets) (exempt, after bool) {
	image, shown, url, ref := m[1], m[2], m[3], m[4]
	var to targets
	found := url != ""
	if found {
		to = targetsOf([]string{url})
	} else {
		to, found = sure()[label(ref)]
	}
	if found && !to.misnamed(shown) {
		return true, false
	}
	return false, url != "" && odd(image, url)
}

// targets is what the text of a badge's image is checked against: the URLs of its link,
// read once however many badges share them.
type targets struct {
	bad  bool            // one of them is no URL
	urls map[string]bool // as they really go
	// hosts are the parts of their hosts, last first, as far as all of them agree
	hosts hostParts
}

func targetsOf(urls []string) targets {
	to := targets{urls: map[string]bool{}}
	for i, url := range urls {
		url = target(url)
		to.urls[url] = true
		if _, err := split(url); err != nil {
			to.bad = true
			continue
		}
		parts := partsOf(host(url))
		if i > 0 {
			parts = parts[:to.hosts.agreeing(parts)]
		}
		to.hosts = parts
	}
	return to
}

// hostParts are the parts of a host between its dots, last first.
type hostParts []string

func partsOf(host string) hostParts {
	parts := strings.Split(host, ".")
	slices.Reverse(parts)
	return parts
}

// agreeing is how many parts a and b share from the start.
func (a hostParts) agreeing(b hostParts) int {
	n := 0
	for n < len(a) && n < len(b) && a[n] == b[n] {
		n++
	}
	return n
}

// misnamed: shown names a host that one of the URLs is not on (oddShown, for all of them
// at once); a file name in a path counts for nothing.
func (to targets) misnamed(shown string) bool {
	if to.bad {
		return true
	}
	shown = strings.TrimFunc(emphasis.Replace(Unescape(shown)), aroundHost)
	if isPostID(shown) {
		return len(to.urls) != 1 || !to.urls[shown]
	}
	if !isName(shown) && !isAddress(shown) {
		return false
	}
	want := partsOf(host(shown))
	return to.hosts.agreeing(want) < len(want)
}

// defines is the label of the definition whose `[` stands at at, the start of rest; ""
// for indented code.
func defines(r []rune, at int, rest string) string {
	m := labelAtRE.FindStringSubmatch(rest)
	if m == nil || indented(r, at) >= 4 {
		return ""
	}
	return label(m[1])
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

// sureTargets are, by label, the URLs of every label a definition of which stands that
// Mattermost takes for sure.
func sureTargets(r []rune) map[string]targets {
	text := string(r)
	defs, lines := definitions(text)
	many := map[string]int{}
	for k := range lines {
		many[k] = 2
	}
	starts := definitionLines(r, many)
	out := map[string]targets{}
	off := 0 // where r[at] stands in text
	for at, c := range r {
		if starts[at] {
			ref := defines(r, at, text[off:])
			if _, done := out[ref]; !done && len(defs[ref]) > 0 {
				out[ref] = targetsOf(defs[ref])
			}
		}
		off += utf8.RuneLen(c)
	}
	return out
}

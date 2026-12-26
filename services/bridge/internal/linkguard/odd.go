package linkguard

import (
	"regexp"
	"strings"
	"unicode"
)

// hidden are the characters that hide where a link goes: bidi controls,
// zero-width characters, the soft hyphen (links.py _HIDDEN).
var hidden = regexp.MustCompile(`[\x{00ad}\x{061c}\x{180e}\x{200b}-\x{200f}\x{202a}-\x{202e}\x{2060}-\x{2064}\x{2066}-\x{2069}\x{feff}]`)

// oddHost is a host in non-ASCII or punycode, or hidden characters in the URL.
func oddHost(url string) bool {
	h := host(url)
	return !isASCII(h) || strings.Contains(h, "xn--") || hidden.MatchString(url)
}

// odd is a link that is not what it shows (links.py _odd, no permalinks).
// emphasis is what a label may wear inside a host without hiding it.
var emphasis = strings.NewReplacer("`", "", "*", "", "~", "")

// quoteRE is the `>` of a quote at the start of a label's line.
var quoteRE = regexp.MustCompile(`\n(?:[ \t]*>)+`)

// imageRE: an image in a label (`[![text]()host](…)`): the label is read without it and
// with its text in its place.
var imageRE = regexp.MustCompile(`!\[([^\[\]]*)\](?:\((?:[^()\n]|\([^()\n]*\))*\)|\[[^\[\]\n]*\])?`)

// target is a destination as Mattermost reads its references and escapes, without the
// blanks a reference may spell before it.
func target(url string) string { return strings.TrimLeft(Unescape(url), " \t\r\n\f\v") }

// aroundHost: what a label may wear around the host without hiding it: brackets, `_` and
// blanks of any script.
func aroundHost(c rune) bool { return c == '_' || c == '[' || c == ']' || isSpace(c) }

func odd(label, url string) bool {
	url = target(url)
	if hidden.MatchString(label) || oddHost(url) {
		return true
	}
	p, err := split(url)
	if err != nil {
		return true
	}
	switch p.scheme {
	case "", "http", "https", "mailto":
	default:
		return true
	}
	if strings.Contains(p.netloc, "@") {
		return true
	}
	label = quoteRE.ReplaceAllString(label, "\n")
	return oddShown(imageRE.ReplaceAllString(label, ""), url, p.path) ||
		imageRE.MatchString(label) && oddShown(imageRE.ReplaceAllString(label, "$1"), url, p.path)
}

// oddShown: the text shown names a post or a host that the target is not.
func oddShown(label, url, path string) bool {
	label = labelText(Unescape(label))
	if isPostID(label) {
		return url != label
	}
	return misnames(label, url, path)
}

// labelText is a label without what it may wear around a host.
func labelText(label string) string {
	return strings.TrimFunc(emphasis.Replace(label), aroundHost)
}

// misnames: the label names another host than url, with the path `path`, goes to.
func misnames(label, url, path string) bool {
	name := isName(label)
	if !name && !isAddress(label) {
		return false
	}
	shown, target := host(label), host(url)
	if target == shown || strings.HasSuffix(target, "."+shown) {
		return false
	}
	// `README.md` is a file name, not a host, where the link ends in it.
	return !(name && isFile(label) && strings.HasSuffix(path, label))
}

// fileExtensions are those a file name in a post really has (filenames.py),
// never `com` or `zip`. `md`, `py` and `sh` are top-level domains too: accepted (RT-6.15).
var fileExtensions = map[string]bool{
	"cfg": true, "conf": true, "css": true, "csv": true, "docx": true, "gif": true,
	"go": true, "gz": true, "html": true, "ini": true, "jpeg": true, "jpg": true,
	"js": true, "json": true, "lock": true, "log": true, "md": true, "mjs": true,
	"mod": true, "pdf": true, "png": true, "pptx": true, "py": true, "rst": true,
	"sh": true, "sql": true, "sum": true, "svg": true, "tgz": true, "toml": true,
	"ts": true, "tsv": true, "tsx": true, "txt": true, "xlsx": true, "xml": true,
	"yaml": true, "yml": true,
}

func isFile(name string) bool {
	return fileExtensions[strings.ToLower(name[strings.LastIndexByte(name, '.')+1:])]
}

// writtenOut is the label plus the full ASCII URL.
func writtenOut(label, url string) string {
	label, full := trimSpace(hidden.ReplaceAllString(label, "")), ascii(target(url))
	if label != "" && label != full {
		return label + " (" + full + ")"
	}
	return full
}

// removed is the label alone, for a usage past the growth bound.
func removed(label string) string {
	if label = trimSpace(hidden.ReplaceAllString(label, "")); label != "" {
		return label + " (link removed)"
	}
	return "(link removed)"
}

func trimSpace(s string) string { return strings.TrimFunc(s, isSpace) }

// isPostID is a 26-character id of lower-case letters and digits with both.
func isPostID(s string) bool {
	if len(s) != 26 {
		return false
	}
	letter, digit := false, false
	for i := 0; i < len(s); i++ {
		switch c := s[i]; {
		case c >= 'a' && c <= 'z':
			letter = true
		case c >= '0' && c <= '9':
			digit = true
		default:
			return false
		}
	}
	return letter && digit
}

func isWordOrDash(c rune) bool { return c == '-' || isWord(c) }

func allWordOrDash(s string) bool {
	for _, c := range s {
		if !isWordOrDash(c) {
			return false
		}
	}
	return s != ""
}

// isName is a label that names a host: dotted, its last part starting with a
// letter (a top-level domain, xn-- too), or an IPv4 address (links.py _NAME).
func isName(s string) bool {
	segs := strings.Split(s, ".")
	if len(segs) < 2 {
		return false
	}
	if isIPv4(segs) {
		return true
	}
	for _, seg := range segs[:len(segs)-1] {
		if !allWordOrDash(seg) {
			return false
		}
	}
	last := []rune(segs[len(segs)-1])
	return len(last) > 0 && isWord(last[0]) && last[0] != '_' && !unicode.IsDigit(last[0]) && allWordOrDash(string(last[1:])+"x")
}

func isIPv4(segs []string) bool {
	if len(segs) != 4 {
		return false
	}
	for _, seg := range segs {
		if n := len([]rune(seg)); n < 1 || n > 3 {
			return false
		}
		for _, c := range seg {
			if c < '0' || c > '9' {
				return false
			}
		}
	}
	return true
}

// isAddress is a label with `://` in it, or one that starts with `www.` or with
// `host.tld/` (links.py _ADDRESS).
func isAddress(s string) bool {
	if strings.Contains(s, "://") || len(s) >= 4 && strings.EqualFold(s[:4], "www.") {
		return true
	}
	i, segs := 0, 0
	r := []rune(s)
	for {
		j := i
		for j < len(r) && isWordOrDash(r[j]) {
			j++
		}
		if j == i {
			return false
		}
		segs++
		i = j
		if i < len(r) && r[i] == '/' {
			return segs >= 2
		}
		if i >= len(r) || r[i] != '.' {
			return false
		}
		i++
	}
}

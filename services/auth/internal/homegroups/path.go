// Package homegroups is what a home's Keycloak groups need beside the directory (ADR-043): the
// rules of a group path, the operator's list of allowed groups, the exact match against a token's
// group claim, the realm read of a group's direct members and the warning about a mapper that
// writes short names (RT-6.61).
package homegroups

import (
	"errors"
	"fmt"
	"strings"
	"unicode"
	"unicode/utf8"

	"golang.org/x/text/unicode/norm"
)

const (
	// MaxPathBytes bounds a whole path.
	MaxPathBytes = 255
	// MaxSegments bounds the segments of a path.
	MaxSegments = 8
	// MaxSegmentRunes bounds one segment, in characters.
	MaxSegmentRunes = 100
	// punctuation is the punctuation a segment may hold beside letters, digits, marks and the space.
	punctuation = "-_.,'()&+@#"
)

// ErrPath marks a string that is no group path for a home.
var ErrPath = errors.New("not a group path")

// CheckPath refuses what is no group path for a home (ADR-043 point 2): a leading "/", 1 to 8
// segments split by "/", each 1 to 100 characters of Unicode letters, digits, marks, the space
// U+0020 and -_.,'()&+@#, in NFC, with no space at a segment's start or end and no two spaces in a
// row; at most 255 bytes. There is no escaping, so a name with "/", "~", a control or another white
// space character cannot be named. These are not token.CheckGroup's rules, which refuse any space.
func CheckPath(p string) error {
	if err := checkWhole(p); err != nil {
		return err
	}
	segs := strings.Split(p[1:], "/")
	if len(segs) > MaxSegments {
		return fmt.Errorf("%w: more than %d segments", ErrPath, MaxSegments)
	}
	for _, s := range segs {
		if err := checkSegment(s); err != nil {
			return err
		}
	}
	return nil
}

// checkWhole is what the whole string must be: a "/" first, at most MaxPathBytes, valid UTF-8 in
// NFC.
func checkWhole(p string) error {
	switch {
	case !strings.HasPrefix(p, "/"):
		return fmt.Errorf("%w: it must start with \"/\" (the group's full path)", ErrPath)
	case len(p) > MaxPathBytes:
		return fmt.Errorf("%w: longer than %d bytes", ErrPath, MaxPathBytes)
	case !utf8.ValidString(p):
		return fmt.Errorf("%w: not UTF-8", ErrPath)
	case !norm.NFC.IsNormalString(p):
		return fmt.Errorf("%w: not in Unicode NFC", ErrPath)
	}
	return nil
}

// checkSegment is one segment's rule.
func checkSegment(s string) error {
	n := utf8.RuneCountInString(s)
	switch {
	case n == 0:
		return fmt.Errorf("%w: an empty segment", ErrPath)
	case n > MaxSegmentRunes:
		return fmt.Errorf("%w: a segment longer than %d characters", ErrPath, MaxSegmentRunes)
	}
	if err := checkSpacesAndDots(s); err != nil {
		return err
	}
	if i := strings.IndexFunc(s, notSegmentRune); i >= 0 {
		r, _ := utf8.DecodeRuneInString(s[i:])
		return fmt.Errorf("%w: the character %U is not allowed", ErrPath, r)
	}
	return nil
}

// checkSpacesAndDots is a non-empty segment's rule for spaces and dots.
func checkSpacesAndDots(s string) error {
	switch {
	case strings.HasPrefix(s, " "), strings.HasSuffix(s, " "):
		return fmt.Errorf("%w: a space at a segment's start or end", ErrPath)
	case strings.Contains(s, "  "):
		return fmt.Errorf("%w: two spaces in a row", ErrPath)
	case s == ".", s == "..":
		return fmt.Errorf("%w: a segment \".\" or \"..\" (read in a URL, it would name another group)", ErrPath)
	}
	return nil
}

// notSegmentRune says which characters a segment may not hold.
func notSegmentRune(r rune) bool {
	return !(unicode.IsLetter(r) || unicode.IsDigit(r) || unicode.IsMark(r) || r == ' ' || strings.ContainsRune(punctuation, r))
}

// Has says whether the token's group claim holds the path exactly, byte for byte, by a claim entry
// that is itself a group path (ADR-043 point 2). Never token.InGroup: a short name, a top-level
// group without its "/", a client role or a realm role never counts.
func Has(claim []string, path string) bool {
	if CheckPath(path) != nil {
		return false
	}
	for _, g := range claim {
		if g == path {
			return true
		}
	}
	return false
}

// MemberGroupPath is a group setting as a full path: a short name is read as the top-level
// group, as token.InGroup reads it.
func MemberGroupPath(name string) string {
	if strings.HasPrefix(name, "/") {
		return name
	}
	return "/" + name
}

// holds says whether the path p is the group g or one above it; an empty p holds nothing.
func holds(p, g string) bool {
	if p == "" {
		return false
	}
	return p == g || strings.HasPrefix(g, p+"/")
}

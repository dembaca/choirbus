package homegroups

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
)

// maxListBytes bounds the operator's list file; MaxListed the paths it may name.
const (
	maxListBytes = 1 << 20
	MaxListed    = 1000
)

// ErrList marks an operator's list or parent that refuses the start.
var ErrList = errors.New("home groups")

// Allowed is the operator's say on which groups a home may name (ADR-043 point 3): the paths of
// the list file (CB_AUTH_HOME_GROUPS_FILE) and every path below one parent (CB_AUTH_HOME_GROUP_PARENT).
// A nil *Allowed allows nothing: without the settings no home names a group.
type Allowed struct {
	listed []string // sorted, each once
	parent string
}

// Source is where the operator's say comes from: the list file (CB_AUTH_HOME_GROUPS_FILE, "" for
// none) and the parent (CB_AUTH_HOME_GROUP_PARENT, "" for none).
type Source struct {
	File   string
	Parent string
}

// Load reads the list file and the parent; both empty is nil, no groups. A line that is neither
// blank, a "#" comment nor a group path refuses, naming its number: nothing is trimmed, since a
// space is part of a name.
func Load(src Source) (*Allowed, error) {
	var data []byte
	if src.File != "" {
		b, err := src.read()
		if err != nil {
			return nil, err
		}
		data = b
	}
	return Parse(data, src.Parent)
}

func (src Source) read() ([]byte, error) {
	f, err := os.Open(src.File)
	if err != nil {
		return nil, fmt.Errorf("%w: CB_AUTH_HOME_GROUPS_FILE: %v", ErrList, err)
	}
	defer f.Close()
	b, err := io.ReadAll(io.LimitReader(f, maxListBytes+1))
	if err != nil {
		return nil, fmt.Errorf("%w: CB_AUTH_HOME_GROUPS_FILE: %v", ErrList, err)
	}
	if len(b) > maxListBytes {
		return nil, fmt.Errorf("%w: CB_AUTH_HOME_GROUPS_FILE: larger than %d bytes", ErrList, maxListBytes)
	}
	return b, nil
}

// Parse is Load over the list's bytes.
func Parse(data []byte, parent string) (*Allowed, error) {
	if parent != "" {
		if err := CheckPath(parent); err != nil {
			return nil, fmt.Errorf("%w: CB_AUTH_HOME_GROUP_PARENT %q: %v", ErrList, parent, err)
		}
	}
	listed, err := parseLines(data)
	if err != nil {
		return nil, err
	}
	if len(listed) == 0 && parent == "" {
		return nil, nil
	}
	slices.Sort(listed)
	return &Allowed{listed: listed, parent: parent}, nil
}

func parseLines(data []byte) ([]string, error) {
	var out lines
	sc := bufio.NewScanner(bytes.NewReader(data))
	sc.Buffer(make([]byte, 0, 4096), maxListBytes)
	for n := 1; sc.Scan(); n++ {
		line := sc.Text()
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		if err := out.check(line); err != nil {
			return nil, fmt.Errorf("%w: CB_AUTH_HOME_GROUPS_FILE line %d: %v", ErrList, n, err)
		}
		out = append(out, line)
	}
	if len(out) > MaxListed {
		return nil, fmt.Errorf("%w: CB_AUTH_HOME_GROUPS_FILE: more than %d groups", ErrList, MaxListed)
	}
	return out, sc.Err()
}

// lines are the list's group lines read so far.
type lines []string

// check checks one line of the list against the path rules and the lines before it.
func (before lines) check(line string) error {
	if err := CheckPath(line); err != nil {
		return fmt.Errorf("%q: %v (nothing is trimmed: a space at the start or end refuses)", line, err)
	}
	if slices.Contains(before, line) {
		return fmt.Errorf("%q is listed twice", line)
	}
	return nil
}

// On says whether any group is allowed at all.
func (a *Allowed) On() bool { return a != nil }

// Allows says whether a home may name the path now: listed, or below the parent.
func (a *Allowed) Allows(p string) bool {
	if a == nil || CheckPath(p) != nil {
		return false
	}
	if _, ok := slices.BinarySearch(a.listed, p); ok {
		return true
	}
	return a.parent != "" && strings.HasPrefix(p, a.parent+"/")
}

// Listed are the listed paths, sorted: what the Manage page offers to choose from.
func (a *Allowed) Listed() []string {
	if a == nil {
		return nil
	}
	return slices.Clone(a.listed)
}

// Parent is the parent path, "" without one.
func (a *Allowed) Parent() string {
	if a == nil {
		return ""
	}
	return a.parent
}

// Role is one of the bus's own role groups: the setting's name (CB_AUTH_MEMBER_GROUP …) and its
// group, as the group mapper writes it, with or without the leading "/".
type Role struct {
	Setting string
	Group   string
}

// Reserved refuses a list or parent that is, or holds, one of the bus's own role groups (ADR-043
// point 3). A role with an empty group is skipped.
func (a *Allowed) Reserved(roles []Role) error {
	if a == nil {
		return nil
	}
	sorted := slices.Clone(roles)
	slices.SortFunc(sorted, func(x, y Role) int { return strings.Compare(x.Setting, y.Setting) }) // the same message at every start
	for _, r := range sorted {
		if err := a.reserved(r); err != nil {
			return err
		}
	}
	return nil
}

func (a *Allowed) reserved(r Role) error {
	if r.Group == "" {
		return nil
	}
	role := MemberGroupPath(r.Group)
	for _, p := range slices.Concat(a.listed, []string{a.parent}) {
		if holds(p, role) {
			return fmt.Errorf("%w: %q is or holds %s (%q): the bus's own role groups are never a home's group", ErrList, p, r.Setting, r.Group)
		}
	}
	return nil
}

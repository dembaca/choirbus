package homegroups

// RT-6.61: the path rules, the operator's list, the exact match, the short-name warning and the
// realm read of a group's people, cached and cut to the bus's member group.

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// want fails the test with the message when ok is false.
func want(t *testing.T, ok bool, format string, args ...any) {
	t.Helper()
	if !ok {
		t.Errorf(format, args...)
	}
}

// must stops the test at an unexpected error.
func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// wantErr checks that err is target and its text holds each of the parts.
func wantErr(t *testing.T, err, target error, parts ...string) {
	t.Helper()
	want(t, errors.Is(err, target), "%v, want %v", err, target)
	for _, p := range parts {
		want(t, err != nil && strings.Contains(err.Error(), p), "%v, want %q in it", err, p)
	}
}

func pathPasses(t *testing.T, p string) {
	t.Helper()
	want(t, CheckPath(p) == nil, "%q refused: %v", p, CheckPath(p))
}

func pathRefused(t *testing.T, p, why string) {
	t.Helper()
	err := CheckPath(p)
	want(t, errors.Is(err, ErrPath), "%q (%s) passed: %v", p, why, err)
}

func TestAGroupPathFollowsItsOwnRulesSpacesIncluded(t *testing.T) {
	good := []string{"/x", "/teams/alpha", "/Team Blue", "/teams/alpha/with space", "/Ärzte & Pflege",
		"/a-b_c.d,e'f(g)h&i+j@k#l", "/" + strings.Repeat("a", 100), "/1/2/3/4/5/6/7/8", "/café"}
	for _, p := range good {
		pathPasses(t, p)
	}
	bad := map[string]string{
		"":                             "empty",
		"x":                            "no leading slash",
		"teams/alpha":                  "no leading slash",
		"/":                            "an empty segment",
		"/teams/":                      "a trailing slash",
		"/teams//alpha":                "an empty segment",
		"/ Team":                       "a space at the start",
		"/Team ":                       "a space at the end",
		"/Team  Blue":                  "two spaces",
		"/Team\tBlue":                  "a tab",
		"/Team\u00a0Blue":              "a no-break space",
		"/a~b":                         "a tilde",
		"/a\x00b":                      "a control",
		"/a*b":                         "a star",
		"/cafe\u0301":                  "not NFC",
		"/" + strings.Repeat("a", 101): "a segment over 100",
		"/1/2/3/4/5/6/7/8/9":           "nine segments",
		"/" + strings.Repeat("ä", 100) + "/" + strings.Repeat("b", 60): "over 255 bytes",
		"/\xff": "not UTF-8",
	}
	for p, why := range bad {
		pathRefused(t, p, why)
	}
}

func TestOnlyTheExactPathInTheClaimCounts(t *testing.T) {
	claim := []string{"alpha", "teams/alpha", "/teams/alpha/sub", "/Team Blue", "/TEAMS/ALPHA"}
	for _, p := range []string{"/teams/alpha", "/alpha", "/teams"} {
		want(t, !Has(claim, p), "%q counted by a short name, a subgroup or another case", p)
	}
	for _, p := range []string{"/Team Blue", "/teams/alpha/sub"} {
		want(t, Has(claim, p), "the exact path %q did not count", p)
	}
	want(t, !Has([]string{"/a  b"}, "/a  b"), "a claim that fails the path rules counted")
}

// allows checks which paths a are allowed and which not.
func allows(t *testing.T, a *Allowed, yes, no []string) {
	t.Helper()
	for _, p := range yes {
		want(t, a.Allows(p), "%q not allowed", p)
	}
	for _, p := range no {
		want(t, !a.Allows(p), "%q allowed", p)
	}
}

// badList checks that the list text refuses at the line.
func badList(t *testing.T, text, line string) {
	t.Helper()
	_, err := Parse([]byte(text), "")
	wantErr(t, err, ErrList, line+":")
}

func TestTheOperatorsListSkipsCommentsAndStopsAtABadLineByItsNumber(t *testing.T) {
	a, err := Parse([]byte("# allowed\n\n/teams/alpha\n/Team Blue\n#/off\n"), "")
	must(t, err)
	want(t, slices.Equal(a.Listed(), []string{"/Team Blue", "/teams/alpha"}), "listed %v", a.Listed())
	allows(t, a, []string{"/Team Blue"}, []string{"/off", "/teams/alpha/sub"})
	for text, line := range map[string]string{
		"/ok\n/bad \n":          "line 2",
		"/ok\n\n  \n":           "line 3",
		"/ok\n/ok\n":            "line 2",
		"teams/alpha\n":         "line 1",
		"# c\n/ok\n/a\u00a0b\n": "line 3",
		"/ok\n/x//y\n":          "line 2",
		"/a, /b\n":              "line 1",
		"/ok\n/two  spaces\n":   "line 2",
	} {
		badList(t, text, line)
	}
}

func TestCRLFLineEndsAreLineEndsAndNoSettingsAllowNothing(t *testing.T) {
	crlf, err := Parse([]byte("/a\r\n/b\r\n"), "")
	must(t, err) // a line end, not trimming
	allows(t, crlf, []string{"/a", "/b"}, nil)
	a, err := Parse(nil, "")
	must(t, err)
	want(t, a == nil, "no settings gave %v", a)
	want(t, !a.On(), "no settings: on")
	allows(t, a, nil, []string{"/x"})
}

func TestTheParentAllowsWhatIsBelowItAndABadOneRefuses(t *testing.T) {
	p, err := Parse(nil, "/teams")
	must(t, err)
	allows(t, p, []string{"/teams/alpha", "/teams/alpha/sub"}, []string{"/teams", "/teamsx/a"})
	_, err = Parse(nil, "/bad ")
	wantErr(t, err, ErrList, "CB_AUTH_HOME_GROUP_PARENT")
}

func TestTheListFileIsReadAsItIs(t *testing.T) {
	f := filepath.Join(t.TempDir(), "groups")
	must(t, os.WriteFile(f, []byte("/Team Blue\n"), 0o600))
	a, err := Load(Source{File: f})
	must(t, err)
	allows(t, a, []string{"/Team Blue"}, nil)
	_, err = Load(Source{File: filepath.Join(t.TempDir(), "none")})
	wantErr(t, err, ErrList)
}

var busRoles = []Role{{Setting: "CB_AUTH_MEMBER_GROUP", Group: "bus-members"}, {Setting: "CB_AUTH_DIRECTORY_ADMIN_GROUP", Group: "/ops/admins"},
	{Setting: "CB_AUTH_APPROVER_GROUP", Group: ""}, {Setting: "CB_AUTH_OPERATOR_GROUP", Group: "/ops/operators"}}

// reservedRefuses checks that the list and parent refuse, naming the setting.
func reservedRefuses(t *testing.T, list, parent, setting string) {
	t.Helper()
	a, err := Parse([]byte(list), parent)
	must(t, err)
	wantErr(t, a.Reserved(busRoles), ErrList, setting)
}

func TestTheBussOwnRoleGroupsAreNeverAllowed(t *testing.T) {
	for _, c := range []struct{ list, parent, want string }{
		{"/bus-members\n", "", "CB_AUTH_MEMBER_GROUP"}, // the short name is the top-level group
		{"/ops/admins\n", "", "CB_AUTH_DIRECTORY_ADMIN_GROUP"},
		{"/ops\n", "", "CB_AUTH_DIRECTORY_ADMIN_GROUP"}, // holds it
		{"", "/ops", "CB_AUTH_DIRECTORY_ADMIN_GROUP"},   // a parent that holds it
		{"", "/bus-members", "CB_AUTH_MEMBER_GROUP"},
	} {
		reservedRefuses(t, c.list, c.parent, c.want)
	}
	a, err := Parse([]byte("/teams/alpha\n/ops/other\n/bus-members-x\n"), "/teams")
	must(t, err)
	want(t, a.Reserved(busRoles) == nil, "a list apart from the roles: %v", a.Reserved(busRoles))
}

func TestTheShortNameWarningOnlyWithGroupsAndOnceAnHour(t *testing.T) {
	var h Hints
	now := time.Unix(1_000_000, 0)
	want(t, !h.ShortOnly("s", nil, now), "a nil claim warned")
	want(t, !h.ShortOnly("s", []string{}, now), "an empty claim warned")
	want(t, !h.ShortOnly("s", []string{"alpha", "/teams/alpha"}, now), "a claim with a full path warned")
	want(t, h.ShortOnly("s", []string{"alpha", "member"}, now), "short names only: no warning")
	want(t, !h.ShortOnly("s", []string{"alpha"}, now.Add(59*time.Minute)), "warned again within the hour")
	want(t, h.ShortOnly("t", []string{"alpha"}, now), "not once an hour per identity")
	want(t, h.ShortOnly("s", []string{"alpha"}, now.Add(time.Hour)), "no warning after the hour")
}

type fakeRealm struct {
	groups      map[string][]string
	fail        map[string]error
	reads       map[string]int
	memberReads int
}

func newFakeRealm(groups map[string][]string) *fakeRealm {
	return &fakeRealm{groups: groups, fail: map[string]error{}, reads: map[string]int{}}
}

func (f *fakeRealm) MemberGroupMembers(ctx context.Context, path string) ([]string, error) {
	f.memberReads++
	return f.GroupMembers(ctx, path)
}

func (f *fakeRealm) GroupMembers(_ context.Context, path string) ([]string, error) {
	f.reads[path]++
	if err := f.fail[path]; err != nil {
		return nil, err
	}
	subs, ok := f.groups[path]
	if !ok {
		return nil, ErrNoGroup
	}
	return subs, nil
}

// members checks the people the expander gives for the path.
func members(t *testing.T, e *Expander, path string, subs []string) {
	t.Helper()
	got, err := e.GroupMembers(context.Background(), path)
	must(t, err)
	want(t, slices.Equal(got, subs), "%s: %v, want %v", path, got, subs)
}

func TestAGroupsPeopleAreThoseAlsoInTheMemberGroupCachedAMinute(t *testing.T) {
	r := newFakeRealm(map[string][]string{"/bus": {"a", "b", "c"}, "/teams/alpha": {"b", "x", "a"}})
	e := NewExpander(r, "bus") // a short name is read as the top-level group
	now := time.Unix(2_000_000, 0)
	e.SetClock(func() time.Time { return now })
	members(t, e, "/teams/alpha", []string{"a", "b"}) // x is not in the member group
	r.groups["/teams/alpha"] = []string{"c"}
	members(t, e, "/teams/alpha", []string{"a", "b"})
	want(t, r.reads["/teams/alpha"] == 1, "not cached: %d reads", r.reads["/teams/alpha"])
	now = now.Add(CacheFor)
	members(t, e, "/teams/alpha", []string{"c"}) // read again after the minute
}

func TestAFailedMemberGroupReadAndABigGroupGiveNobody(t *testing.T) {
	r := newFakeRealm(map[string][]string{"/bus": {"a"}, "/teams/alpha": {"a"}})
	e := NewExpander(r, "/bus")
	r.fail["/bus"] = errors.New("realm down")
	got, err := e.GroupMembers(context.Background(), "/teams/alpha")
	want(t, err != nil, "a failed member group read gave no error")
	want(t, got == nil, "a failed member group read gave %v", got)
	delete(r.fail, "/bus")
	r.groups["/big"] = make([]string, MaxGroupMembers+1)
	_, err = e.GroupMembers(context.Background(), "/big")
	wantErr(t, err, ErrTooMany)
}

func TestTheMemberGroupMustBeAGroupOfTheRealm(t *testing.T) {
	r := newFakeRealm(map[string][]string{"/bus": {"a"}})
	size, err := NewExpander(r, "/bus").CheckMemberGroup(context.Background())
	must(t, err)
	want(t, size == 1, "the member group's size %d", size)
	// a role in the claim passes token.InGroup, but group-by-path finds nothing
	_, err = NewExpander(r, "bus-role").CheckMemberGroup(context.Background())
	wantErr(t, err, ErrNoGroup, "CB_AUTH_MEMBER_GROUP", "/bus-role")
}

// A "." or ".." segment would name another group in a path read as a URL: refused.
func TestDotSegmentsAreRefused(t *testing.T) {
	for _, p := range []string{"/.", "/..", "/teams/./alpha", "/teams/../alpha", "/teams/.."} {
		wantErr(t, CheckPath(p), ErrPath, `"." or ".."`)
	}
	pathPasses(t, "/a.b")
	pathPasses(t, "/...")
}

// bigGroup is n user ids, u0000 on.
func bigGroup(n int) []string {
	out := make([]string, n)
	for i := range out {
		out[i] = fmt.Sprintf("u%05d", i)
	}
	return out
}

// The member group is read up to its own bound, far above a home group's.
func TestAMemberGroupOverAThousandIsReadInFull(t *testing.T) {
	r := newFakeRealm(map[string][]string{"/bus": bigGroup(1500), "/teams/alpha": {"u00001", "u01499", "x"}})
	members(t, NewExpander(r, "/bus"), "/teams/alpha", []string{"u00001", "u01499"})
	want(t, r.memberReads == 1, "the member group was not read by its own read: %d", r.memberReads)
}

// Past its bound the member group gives no home's group people at all, never a list cut short;
// a home's group keeps its own, lower bound even at the member group's path.
func TestAMemberGroupPastItsBoundGivesNobody(t *testing.T) {
	r := newFakeRealm(map[string][]string{"/bus": bigGroup(MaxMemberGroup + 1), "/teams/alpha": {"u00001"}})
	e := NewExpander(r, "/bus")
	_, err := e.GroupMembers(context.Background(), "/teams/alpha")
	wantErr(t, err, ErrTooMany, "/bus")
	r.groups["/bus"] = bigGroup(MaxGroupMembers + 1)
	_, err = e.GroupMembers(context.Background(), "/teams/alpha")
	must(t, err)
	_, err = e.GroupMembers(context.Background(), "/bus") // cached as the member group, but too many for a home's group
	wantErr(t, err, ErrTooMany)
}

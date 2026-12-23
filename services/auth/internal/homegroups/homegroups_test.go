package homegroups

// RT-6.61: the path rules, the operator's list, the exact match, the short-name warning and the
// realm read of a group's people, cached and cut to the bus's member group.

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestAGroupPathFollowsItsOwnRulesSpacesIncluded(t *testing.T) {
	good := []string{"/x", "/teams/alpha", "/Team Blue", "/teams/alpha/with space", "/Ärzte & Pflege",
		"/a-b_c.d,e'f(g)h&i+j@k#l", "/" + strings.Repeat("a", 100), "/1/2/3/4/5/6/7/8", "/café"}
	for _, p := range good {
		if err := CheckPath(p); err != nil {
			t.Errorf("%q refused: %v", p, err)
		}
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
		if err := CheckPath(p); !errors.Is(err, ErrPath) {
			t.Errorf("%q (%s) passed: %v", p, why, err)
		}
	}
}

func TestOnlyTheExactPathInTheClaimCounts(t *testing.T) {
	claim := []string{"alpha", "teams/alpha", "/teams/alpha/sub", "/Team Blue", "/TEAMS/ALPHA"}
	for _, p := range []string{"/teams/alpha", "/alpha", "/teams"} {
		if Has(claim, p) {
			t.Errorf("%q counted by a short name, a subgroup or another case", p)
		}
	}
	if !Has(claim, "/Team Blue") || !Has(claim, "/teams/alpha/sub") {
		t.Error("an exact path did not count")
	}
	if Has([]string{"/a  b"}, "/a  b") {
		t.Error("a claim that fails the path rules counted")
	}
}

func TestTheOperatorsListSkipsCommentsAndStopsAtABadLineByItsNumber(t *testing.T) {
	a, err := Parse([]byte("# allowed\n\n/teams/alpha\n/Team Blue\n#/off\n"), "")
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(a.Listed(), []string{"/Team Blue", "/teams/alpha"}) || !a.Allows("/Team Blue") || a.Allows("/off") || a.Allows("/teams/alpha/sub") {
		t.Fatalf("listed %v", a.Listed())
	}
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
		_, err := Parse([]byte(text), "")
		if !errors.Is(err, ErrList) || !strings.Contains(err.Error(), line+":") {
			t.Errorf("%q: %v, want %s", text, err, line)
		}
	}
	if crlf, err := Parse([]byte("/a\r\n/b\r\n"), ""); err != nil || !crlf.Allows("/a") {
		t.Fatalf("CRLF line ends: %v", err) // a line end, not trimming
	}
	if a, err := Parse(nil, ""); a != nil || err != nil || a.On() || a.Allows("/x") {
		t.Fatalf("no settings: %v %v", a, err)
	}
	p, err := Parse(nil, "/teams")
	if err != nil || !p.Allows("/teams/alpha") || !p.Allows("/teams/alpha/sub") || p.Allows("/teams") || p.Allows("/teamsx/a") {
		t.Fatalf("the parent: %v", err)
	}
	if _, err := Parse(nil, "/bad "); !errors.Is(err, ErrList) || !strings.Contains(err.Error(), "CB_AUTH_HOME_GROUP_PARENT") {
		t.Fatalf("a bad parent: %v", err)
	}
}

func TestTheListFileIsReadAsItIs(t *testing.T) {
	f := filepath.Join(t.TempDir(), "groups")
	if err := os.WriteFile(f, []byte("/Team Blue\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	a, err := Load(f, "")
	if err != nil || !a.Allows("/Team Blue") {
		t.Fatal(err)
	}
	if _, err := Load(filepath.Join(t.TempDir(), "none"), ""); !errors.Is(err, ErrList) {
		t.Fatalf("a missing file: %v", err)
	}
}

func TestTheBussOwnRoleGroupsAreNeverAllowed(t *testing.T) {
	roles := map[string]string{"CB_AUTH_MEMBER_GROUP": "bus-members", "CB_AUTH_DIRECTORY_ADMIN_GROUP": "/ops/admins",
		"CB_AUTH_APPROVER_GROUP": "", "CB_AUTH_OPERATOR_GROUP": "/ops/operators"}
	for _, c := range []struct{ list, parent, want string }{
		{"/bus-members\n", "", "CB_AUTH_MEMBER_GROUP"}, // the short name is the top-level group
		{"/ops/admins\n", "", "CB_AUTH_DIRECTORY_ADMIN_GROUP"},
		{"/ops\n", "", "CB_AUTH_DIRECTORY_ADMIN_GROUP"}, // holds it
		{"", "/ops", "CB_AUTH_DIRECTORY_ADMIN_GROUP"},   // a parent that holds it
		{"", "/bus-members", "CB_AUTH_MEMBER_GROUP"},
	} {
		a, err := Parse([]byte(c.list), c.parent)
		if err != nil {
			t.Fatal(err)
		}
		if err := a.Reserved(roles); !errors.Is(err, ErrList) || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%q %q: %v, want %s", c.list, c.parent, err, c.want)
		}
	}
	a, _ := Parse([]byte("/teams/alpha\n/ops/other\n/bus-members-x\n"), "/teams")
	if err := a.Reserved(roles); err != nil {
		t.Fatalf("a list apart from the roles: %v", err)
	}
}

func TestTheShortNameWarningOnlyWithGroupsAndOnceAnHour(t *testing.T) {
	var h Hints
	now := time.Unix(1_000_000, 0)
	if h.ShortOnly("s", nil, now) || h.ShortOnly("s", []string{}, now) {
		t.Fatal("an empty claim warned")
	}
	if h.ShortOnly("s", []string{"alpha", "/teams/alpha"}, now) {
		t.Fatal("a claim with a full path warned")
	}
	if !h.ShortOnly("s", []string{"alpha", "member"}, now) {
		t.Fatal("short names only: no warning")
	}
	if h.ShortOnly("s", []string{"alpha"}, now.Add(59*time.Minute)) || !h.ShortOnly("t", []string{"alpha"}, now) {
		t.Fatal("not once an hour per identity")
	}
	if !h.ShortOnly("s", []string{"alpha"}, now.Add(time.Hour)) {
		t.Fatal("no warning after the hour")
	}
}

type fakeRealm struct {
	groups map[string][]string
	fail   map[string]error
	reads  map[string]int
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

func TestAGroupsPeopleAreThoseAlsoInTheMemberGroupCachedAMinute(t *testing.T) {
	r := &fakeRealm{groups: map[string][]string{"/bus": {"a", "b", "c"}, "/teams/alpha": {"b", "x", "a"}},
		fail: map[string]error{}, reads: map[string]int{}}
	e := NewExpander(r, "bus") // a short name is read as the top-level group
	now := time.Unix(2_000_000, 0)
	e.SetClock(func() time.Time { return now })
	got, err := e.GroupMembers(context.Background(), "/teams/alpha")
	if err != nil || !slices.Equal(got, []string{"a", "b"}) {
		t.Fatalf("%v %v: x is not in the member group", got, err)
	}
	r.groups["/teams/alpha"] = []string{"c"}
	if got, _ := e.GroupMembers(context.Background(), "/teams/alpha"); !slices.Equal(got, []string{"a", "b"}) || r.reads["/teams/alpha"] != 1 {
		t.Fatalf("not cached: %v, %d reads", got, r.reads["/teams/alpha"])
	}
	now = now.Add(CacheFor)
	if got, _ := e.GroupMembers(context.Background(), "/teams/alpha"); !slices.Equal(got, []string{"c"}) {
		t.Fatalf("not read again after the minute: %v", got)
	}
	r.fail["/bus"] = errors.New("realm down")
	now = now.Add(CacheFor)
	if got, err := e.GroupMembers(context.Background(), "/teams/alpha"); err == nil || got != nil {
		t.Fatalf("a failed member group read gave %v", got)
	}
	r.groups["/big"] = make([]string, MaxGroupMembers+1)
	delete(r.fail, "/bus")
	if _, err := e.GroupMembers(context.Background(), "/big"); !errors.Is(err, ErrTooMany) {
		t.Fatalf("a group over the bound: %v", err)
	}
}

func TestTheMemberGroupMustBeAGroupOfTheRealm(t *testing.T) {
	r := &fakeRealm{groups: map[string][]string{"/bus": {"a"}}, fail: map[string]error{}, reads: map[string]int{}}
	if err := NewExpander(r, "/bus").CheckMemberGroup(context.Background()); err != nil {
		t.Fatal(err)
	}
	// a role in the claim passes token.InGroup, but group-by-path finds nothing
	err := NewExpander(r, "bus-role").CheckMemberGroup(context.Background())
	if !errors.Is(err, ErrNoGroup) || !strings.Contains(err.Error(), "CB_AUTH_MEMBER_GROUP") || !strings.Contains(err.Error(), "/bus-role") {
		t.Fatalf("a member group that is no group: %v", err)
	}
}

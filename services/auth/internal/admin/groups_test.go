package admin

// RT-6.61 (ADR-043 point 4): the home's owner enters and removes groups from the operator's
// allowed list, over the group record's own revision; an administrator's change names the home's
// owner; a halted, retired or offered home's groups do not change; the person's own list of homes
// shows the homes their token's groups give.

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strings"
	"testing"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

const (
	ownerGroups = "/v1/homes/teamhome/groups"
	adminGroups = "/v1/admin/homes/teamhome/groups"
)

type peopleOf map[string][]string

func (p peopleOf) GroupMembers(_ context.Context, path string) ([]string, error) {
	if subs, ok := p[path]; ok {
		return subs, nil
	}
	return nil, errors.New("realm down")
}

// expect fails the test with the message when ok is false.
func expect(t *testing.T, ok bool, format string, args ...any) {
	t.Helper()
	if !ok {
		t.Errorf(format, args...)
	}
}

// noErr stops the test at an unexpected error.
func noErr(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// groupsEnv: carol owns teamhome; the operator allows /teams/alpha and "/Team Blue".
func groupsEnv(t *testing.T, people directory.GroupReader) *homesEnv {
	t.Helper()
	e := setupHomes(t, Config{})
	a, err := homegroups.Parse([]byte("/teams/alpha\n/Team Blue\n"), "")
	noErr(t, err)
	e.store.UseHomeGroups(a, people)
	_, err = e.store.PutChannel(ctx(t), directory.Channel{Name: "teamhome", Owner: "sub-carol", Members: []string{"sub-carol"}}, 0)
	noErr(t, err)
	return e
}

// consoleIn is a console token of owner whose group claim also holds groups.
func (e *homesEnv) consoleIn(owner string, groups ...string) string {
	return e.realm.Token(owner, func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["groups"] = append([]string{testrealm.MemberGroup}, groups...)
	})
}

// groupsCall is one call of a groups route: a GET without a body, a PATCH with one, and the
// If-Match header when ifMatch is set.
type groupsCall struct {
	path    string
	tok     string
	body    string
	code    int
	ifMatch string
}

func (e *homesEnv) groups(t *testing.T, c groupsCall) (groupsView, string) {
	t.Helper()
	method := "GET"
	if c.body != "" {
		method = "PATCH"
	}
	var hdr []string
	if c.ifMatch != "" {
		hdr = []string{"If-Match", c.ifMatch}
	}
	got, out, h := e.do(t, method, c.path, c.tok, c.body, hdr...)
	want(t, method+" "+c.path, got, c.code, out)
	var v groupsView
	if c.code == http.StatusOK {
		noErr(t, json.Unmarshal([]byte(out), &v))
	}
	return v, h.Get("ETag")
}

// ownerCalls makes each call on the owner's route with the token.
func (e *homesEnv) ownerCalls(t *testing.T, tok string, calls []groupsCall) {
	t.Helper()
	for _, c := range calls {
		c.path, c.tok = ownerGroups, tok
		e.groups(t, c)
	}
}

// onlyRow is the view's one group row; the test stops when there is not exactly one.
func onlyRow(t *testing.T, v groupsView, what string) groupRow {
	t.Helper()
	if len(v.Groups) != 1 {
		t.Fatalf("%s: %+v", what, v)
	}
	return v.Groups[0]
}

func TestTheOwnerEntersOnlyAllowedGroupsOverTheRecordsRevision(t *testing.T) {
	e := groupsEnv(t, nil)
	carol := e.console("carol", false)
	v, tag := e.groups(t, groupsCall{path: ownerGroups, tok: carol, code: http.StatusOK})
	expect(t, tag == "", "before: an ETag %q", tag)
	expect(t, len(v.Groups) == 0, "before: groups %+v", v.Groups)
	expect(t, slices.Equal(v.Allowed, []string{"/Team Blue", "/teams/alpha"}), "before: allowed %v", v.Allowed)
	expect(t, !v.MembersListed, "before: members listed")
	e.ownerCalls(t, carol, []groupsCall{
		{body: `{"add":["/teams/beta"]}`, code: http.StatusBadRequest},                // not on the list
		{body: `{"add":["teams/alpha"]}`, code: http.StatusBadRequest},                // no full path
		{body: `{"add":["/Team  Blue"]}`, code: http.StatusBadRequest},                // two spaces
		{body: `{"add":[],"remove":[]}`, code: http.StatusBadRequest},                 // nothing to do
		{body: `{"add":["/teams/alpha"]}`, code: http.StatusConflict, ifMatch: `"7"`}, // no record yet
	})
	v, tag = e.groups(t, groupsCall{path: ownerGroups, tok: carol, body: `{"add":["/Team Blue"]}`, code: http.StatusOK})
	r := onlyRow(t, v, "after the add")
	expect(t, r.Counts, "after the add: does not count: %+v", r)
	expect(t, r.Owner == "sub-carol", "after the add: owner %q", r.Owner)
	expect(t, r.By == "sub-carol", "after the add: by %q", r.By)
	expect(t, strings.Contains(v.Note, "no read right on the realm"), "after the add: note %q", v.Note)
	expect(t, tag != "", "after the add: no ETag")
	e.ownerCalls(t, carol, []groupsCall{
		{body: `{"add":["/teams/alpha"]}`, code: http.StatusPreconditionRequired}, // a record: If-Match
		{body: `{"add":["/teams/alpha"]}`, code: http.StatusConflict, ifMatch: `"999"`},
	})
	v, tag = e.groups(t, groupsCall{path: ownerGroups, tok: carol, body: `{"add":["/teams/alpha"],"remove":["/Team Blue"]}`, code: http.StatusOK, ifMatch: tag})
	r = onlyRow(t, v, "after the change")
	expect(t, r.Path == "/teams/alpha", "after the change: %+v", r)
	// the operator takes /teams/alpha off the list: it shows as no longer allowed, and can go
	a, _ := homegroups.Parse([]byte("/Team Blue\n"), "")
	e.store.UseHomeGroups(a, nil)
	v, _ = e.groups(t, groupsCall{path: ownerGroups, tok: carol, code: http.StatusOK})
	r = onlyRow(t, v, "a group off the list")
	expect(t, !r.Allowed, "a group off the list is allowed: %+v", r)
	expect(t, !r.Counts, "a group off the list counts: %+v", r)
	e.groups(t, groupsCall{path: ownerGroups, tok: carol, body: `{"remove":["/teams/alpha"]}`, code: http.StatusOK, ifMatch: tag})
}

func TestOnlyTheOwnerSeesOrChangesAHomesGroups(t *testing.T) {
	e := groupsEnv(t, nil)
	_, tag := e.groups(t, groupsCall{path: ownerGroups, tok: e.console("carol", false), body: `{"add":["/teams/alpha"]}`, code: http.StatusOK})
	// bob sees no private home: 404; as a member he sees it but owns it not: 403
	bob := e.console("bob", false)
	e.groups(t, groupsCall{path: ownerGroups, tok: bob, code: http.StatusNotFound})
	c, rev, _, _ := e.store.Channel(ctx(t), "teamhome")
	c.Members = append(c.Members, "sub-bob")
	_, err := e.store.PutChannel(ctx(t), c, rev)
	noErr(t, err)
	e.ownerCalls(t, bob, []groupsCall{
		{body: `{"remove":["/teams/alpha"]}`, code: http.StatusForbidden, ifMatch: tag},
		{code: http.StatusForbidden},
	})
}

// The reviewer's third build point: an administrator's add names the home's owner, never the
// administrator, or the group would never count.
func TestAnAdministratorsAddNamesTheHomesOwner(t *testing.T) {
	e := groupsEnv(t, peopleOf{"/teams/alpha": {"sub-dave"}})
	v, _ := e.groups(t, groupsCall{path: adminGroups, tok: e.admin, body: `{"add":["/teams/alpha"]}`, code: http.StatusOK})
	r := onlyRow(t, v, "the administrator's add")
	expect(t, r.Owner == "sub-carol", "owner %q", r.Owner)
	expect(t, r.By == "sub-alice", "by %q", r.By)
	expect(t, r.Counts, "does not count: %+v", r)
	g, _, _, _ := e.store.HomeGroups(ctx(t), "teamhome")
	expect(t, g.Groups[0].Owner == "sub-carol", "the record's owner %q", g.Groups[0].Owner)
	expect(t, g.Groups[0].By == "sub-alice", "the record's by %q", g.Groups[0].By)
	in, _ := e.store.MembershipsOf(ctx(t), directory.Who{Sub: "sub-dave", Claim: []string{"/teams/alpha"}}, []string{"teamhome"})
	expect(t, in["teamhome"], "the administrator's group does not count")
	// the people of a counting group, by anchor, for the owner's view
	expect(t, slices.Equal(r.Members, []string{"sub-dave"}), "members %+v", r)
	expect(t, v.Note == "", "note %q", v.Note)
	expect(t, v.MembersListed, "members not listed")
	// the console's token never takes the admin route
	for _, tok := range []string{e.console("alice", true), e.bob} {
		e.groups(t, groupsCall{path: adminGroups, tok: tok, code: http.StatusForbidden})
	}
}

func TestTheGroupsOfAHaltedRetiredOrOfferedHomeDoNotChange(t *testing.T) {
	// not the owner: 404 or, for the receiver of the offer, who sees the home, 403, before the state
	for name, c := range map[string]struct {
		edit    func(*directory.Channel)
		bobCode int
	}{
		"halted":  {func(c *directory.Channel) { c.Halt = &directory.Halt{By: "sub-carol"} }, http.StatusNotFound},
		"retired": {func(c *directory.Channel) { c.Retired = &directory.Retired{By: "sub-carol"} }, http.StatusNotFound},
		"offered": {func(c *directory.Channel) { c.Offer = &directory.Offer{To: "sub-bob", By: "sub-carol"} }, http.StatusForbidden},
	} {
		t.Run(name, func(t *testing.T) { closedHomeGroups(t, c.edit, c.bobCode) })
	}
}

// closedHomeGroups changes teamhome by edit and checks that neither its owner nor an
// administrator changes its groups, and that bob gets bobCode.
func closedHomeGroups(t *testing.T, edit func(*directory.Channel), bobCode int) {
	e := groupsEnv(t, nil)
	c, rev, _, _ := e.store.Channel(ctx(t), "teamhome")
	edit(&c)
	_, err := e.store.PutChannel(ctx(t), c, rev)
	noErr(t, err)
	const add = `{"add":["/teams/alpha"]}`
	e.groups(t, groupsCall{path: ownerGroups, tok: e.console("carol", false), body: add, code: http.StatusConflict})
	e.groups(t, groupsCall{path: adminGroups, tok: e.admin, body: add, code: http.StatusConflict})
	e.groups(t, groupsCall{path: ownerGroups, tok: e.console("bob", false), body: add, code: bobCode})
}

// memberHomes are the homes /v1/homes lists for tok as a member.
func (e *homesEnv) memberHomes(t *testing.T, tok string) []memberHome {
	t.Helper()
	var out struct {
		Member []memberHome `json:"member"`
	}
	noErr(t, json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", tok, "", http.StatusOK)), &out))
	return out.Member
}

func TestThePersonsListShowsTheHomesTheirTokensGroupsGive(t *testing.T) {
	e := groupsEnv(t, nil)
	e.groups(t, groupsCall{path: ownerGroups, tok: e.console("carol", false), body: `{"add":["/teams/alpha"]}`, code: http.StatusOK})
	got := e.memberHomes(t, e.consoleIn("dave", "/teams/alpha"))
	if len(got) != 1 {
		t.Fatalf("dave through the group: %+v", got)
	}
	expect(t, got[0].Name == "teamhome", "dave through the group: %+v", got[0])
	expect(t, !got[0].Direct, "dave through the group is direct: %+v", got[0])
	expect(t, slices.Equal(got[0].Groups, []string{"/teams/alpha"}), "dave through the group: groups %v", got[0].Groups)
	for _, claim := range [][]string{{"alpha"}, {"/teams/alpha/sub"}, nil} {
		got := e.memberHomes(t, e.consoleIn("dave", claim...))
		expect(t, len(got) == 0, "claim %q: %+v", claim, got)
	}
}

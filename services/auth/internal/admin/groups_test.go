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

type peopleOf map[string][]string

func (p peopleOf) GroupMembers(_ context.Context, path string) ([]string, error) {
	if subs, ok := p[path]; ok {
		return subs, nil
	}
	return nil, errors.New("realm down")
}

// groupsEnv: carol owns teamhome; the operator allows /teams/alpha and "/Team Blue".
func groupsEnv(t *testing.T, people directory.GroupReader) *homesEnv {
	t.Helper()
	e := setupHomes(t, Config{})
	a, err := homegroups.Parse([]byte("/teams/alpha\n/Team Blue\n"), "")
	if err != nil {
		t.Fatal(err)
	}
	e.store.UseHomeGroups(a, people)
	if _, err := e.store.PutChannel(ctx(t), directory.Channel{Name: "teamhome", Owner: "sub-carol", Members: []string{"sub-carol"}}, 0); err != nil {
		t.Fatal(err)
	}
	return e
}

// consoleIn is a console token of owner whose group claim also holds groups.
func (e *homesEnv) consoleIn(owner string, groups ...string) string {
	return e.realm.Token(owner, func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["groups"] = append([]string{testrealm.MemberGroup}, groups...)
	})
}

func (e *homesEnv) groups(t *testing.T, path, tok, body string, code int, hdr ...string) (groupsView, string) {
	t.Helper()
	method := "GET"
	if body != "" {
		method = "PATCH"
	}
	got, out, h := e.do(t, method, path, tok, body, hdr...)
	want(t, method+" "+path, got, code, out)
	var v groupsView
	if code == http.StatusOK {
		if err := json.Unmarshal([]byte(out), &v); err != nil {
			t.Fatal(err)
		}
	}
	return v, h.Get("ETag")
}

func TestTheOwnerEntersOnlyAllowedGroupsOverTheRecordsRevision(t *testing.T) {
	e := groupsEnv(t, nil)
	carol := e.console("carol", false)
	const path = "/v1/homes/teamhome/groups"
	v, tag := e.groups(t, path, carol, "", http.StatusOK)
	if tag != "" || len(v.Groups) != 0 || !slices.Equal(v.Allowed, []string{"/Team Blue", "/teams/alpha"}) || v.MembersListed {
		t.Fatalf("before: %+v %q", v, tag)
	}
	e.groups(t, path, carol, `{"add":["/teams/beta"]}`, http.StatusBadRequest)                   // not on the list
	e.groups(t, path, carol, `{"add":["teams/alpha"]}`, http.StatusBadRequest)                   // no full path
	e.groups(t, path, carol, `{"add":["/Team  Blue"]}`, http.StatusBadRequest)                   // two spaces
	e.groups(t, path, carol, `{"add":[],"remove":[]}`, http.StatusBadRequest)                    // nothing to do
	e.groups(t, path, carol, `{"add":["/teams/alpha"]}`, http.StatusConflict, "If-Match", `"7"`) // no record yet
	v, tag = e.groups(t, path, carol, `{"add":["/Team Blue"]}`, http.StatusOK)
	if len(v.Groups) != 1 || !v.Groups[0].Counts || v.Groups[0].Owner != "sub-carol" || v.Groups[0].By != "sub-carol" ||
		!strings.Contains(v.Note, "no read right on the realm") || tag == "" {
		t.Fatalf("after the add: %+v %q", v, tag)
	}
	e.groups(t, path, carol, `{"add":["/teams/alpha"]}`, http.StatusPreconditionRequired) // a record: If-Match
	e.groups(t, path, carol, `{"add":["/teams/alpha"]}`, http.StatusConflict, "If-Match", `"999"`)
	v, tag = e.groups(t, path, carol, `{"add":["/teams/alpha"],"remove":["/Team Blue"]}`, http.StatusOK, "If-Match", tag)
	if len(v.Groups) != 1 || v.Groups[0].Path != "/teams/alpha" {
		t.Fatalf("after the change: %+v", v)
	}
	// bob sees no private home: 404; as a member he sees it but owns it not: 403
	e.groups(t, path, e.console("bob", false), "", http.StatusNotFound)
	c, rev, _, _ := e.store.Channel(ctx(t), "teamhome")
	c.Members = append(c.Members, "sub-bob")
	if _, err := e.store.PutChannel(ctx(t), c, rev); err != nil {
		t.Fatal(err)
	}
	e.groups(t, path, e.console("bob", false), `{"remove":["/teams/alpha"]}`, http.StatusForbidden, "If-Match", tag)
	e.groups(t, path, e.console("bob", false), "", http.StatusForbidden)
	// the operator takes /teams/alpha off the list: it shows as no longer allowed, and can go
	a, _ := homegroups.Parse([]byte("/Team Blue\n"), "")
	e.store.UseHomeGroups(a, nil)
	v, _ = e.groups(t, path, carol, "", http.StatusOK)
	if len(v.Groups) != 1 || v.Groups[0].Allowed || v.Groups[0].Counts {
		t.Fatalf("a group off the list: %+v", v)
	}
	e.groups(t, path, carol, `{"remove":["/teams/alpha"]}`, http.StatusOK, "If-Match", tag)
}

// The reviewer's third build point: an administrator's add names the home's owner, never the
// administrator, or the group would never count.
func TestAnAdministratorsAddNamesTheHomesOwner(t *testing.T) {
	e := groupsEnv(t, peopleOf{"/teams/alpha": {"sub-dave"}})
	v, _ := e.groups(t, "/v1/admin/homes/teamhome/groups", e.admin, `{"add":["/teams/alpha"]}`, http.StatusOK)
	if len(v.Groups) != 1 || v.Groups[0].Owner != "sub-carol" || v.Groups[0].By != "sub-alice" || !v.Groups[0].Counts {
		t.Fatalf("%+v", v)
	}
	g, _, _, _ := e.store.HomeGroups(ctx(t), "teamhome")
	if g.Groups[0].Owner != "sub-carol" || g.Groups[0].By != "sub-alice" {
		t.Fatalf("the record %+v", g)
	}
	if ok, _ := e.store.MembershipsOf(ctx(t), directory.Who{Sub: "sub-dave", Claim: []string{"/teams/alpha"}}, []string{"teamhome"}); !ok["teamhome"] {
		t.Fatal("the administrator's group does not count")
	}
	// the people of a counting group, by anchor, for the owner's view
	if !slices.Equal(v.Groups[0].Members, []string{"sub-dave"}) || v.Note != "" || !v.MembersListed {
		t.Fatalf("members %+v", v.Groups[0])
	}
	// the console's token never takes the admin route
	e.groups(t, "/v1/admin/homes/teamhome/groups", e.console("alice", true), "", http.StatusForbidden)
	e.groups(t, "/v1/admin/homes/teamhome/groups", e.bob, "", http.StatusForbidden)
}

func TestTheGroupsOfAHaltedRetiredOrOfferedHomeDoNotChange(t *testing.T) {
	for name, edit := range map[string]func(*directory.Channel){
		"halted":  func(c *directory.Channel) { c.Halt = &directory.Halt{By: "sub-carol"} },
		"retired": func(c *directory.Channel) { c.Retired = &directory.Retired{By: "sub-carol"} },
		"offered": func(c *directory.Channel) { c.Offer = &directory.Offer{To: "sub-bob", By: "sub-carol"} },
	} {
		t.Run(name, func(t *testing.T) {
			e := groupsEnv(t, nil)
			c, rev, _, _ := e.store.Channel(ctx(t), "teamhome")
			edit(&c)
			if _, err := e.store.PutChannel(ctx(t), c, rev); err != nil {
				t.Fatal(err)
			}
			e.groups(t, "/v1/homes/teamhome/groups", e.console("carol", false), `{"add":["/teams/alpha"]}`, http.StatusConflict)
			e.groups(t, "/v1/admin/homes/teamhome/groups", e.admin, `{"add":["/teams/alpha"]}`, http.StatusConflict)
			// not the owner: 404 or, for the receiver of the offer, who sees the home, 403, before the state
			code := http.StatusNotFound
			if name == "offered" {
				code = http.StatusForbidden
			}
			e.groups(t, "/v1/homes/teamhome/groups", e.console("bob", false), `{"add":["/teams/alpha"]}`, code)
		})
	}
}

func TestThePersonsListShowsTheHomesTheirTokensGroupsGive(t *testing.T) {
	e := groupsEnv(t, nil)
	e.groups(t, "/v1/homes/teamhome/groups", e.console("carol", false), `{"add":["/teams/alpha"]}`, http.StatusOK)
	member := func(tok string) []memberHome {
		var out struct {
			Member []memberHome `json:"member"`
		}
		if err := json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", tok, "", http.StatusOK)), &out); err != nil {
			t.Fatal(err)
		}
		return out.Member
	}
	got := member(e.consoleIn("dave", "/teams/alpha"))
	if len(got) != 1 || got[0].Name != "teamhome" || got[0].Direct || !slices.Equal(got[0].Groups, []string{"/teams/alpha"}) {
		t.Fatalf("dave through the group: %+v", got)
	}
	for _, claim := range [][]string{{"alpha"}, {"/teams/alpha/sub"}, nil} {
		if got := member(e.consoleIn("dave", claim...)); len(got) != 0 {
			t.Errorf("claim %q: %+v", claim, got)
		}
	}
}

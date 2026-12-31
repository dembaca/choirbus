package admin

import (
	"encoding/json"
	"maps"
	"net/http"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

// The list of homes names the anchors of the members of the caller's own homes, and of those only
// (RT-6.50 step 4, #1495).

// memberAnchors reads `member_anchors` of the token's list of homes; nil when the field is left out.
func (e *homesEnv) memberAnchors(t *testing.T, tok string) map[string]string {
	t.Helper()
	var got struct {
		Anchors map[string]string `json:"member_anchors"`
	}
	noErr(t, json.Unmarshal([]byte(e.send(t, "GET", "/v1/homes", tok, "", http.StatusOK)), &got))
	return got.Anchors
}

func (e *homesEnv) wantAnchors(t *testing.T, who, tok string, want map[string]string) {
	t.Helper()
	if got := e.memberAnchors(t, tok); !maps.Equal(got, want) || (want == nil) != (got == nil) {
		t.Fatalf("%s: member_anchors %v, want %v", who, got, want)
	}
}

func (e *homesEnv) addMembers(t *testing.T, name string, subs ...string) {
	t.Helper()
	c := e.home(t, name)
	c.Members = append(c.Members, subs...)
	_, err := e.store.PutChannel(ctx(t), c, mustRev(t, e, name))
	noErr(t, err)
}

func TestHomeListGivesTheOwnerTheMembersAnchors(t *testing.T) {
	e := setupHomes(t, Config{})
	// a dotted anchor, which stays as the identity record holds it; sub-erin was never on the bus
	_, err := e.store.Login(ctx(t), "sub-firstlast", "first.last", "first.last")
	noErr(t, err)
	_, err = e.store.ClaimFreeAccount(ctx(t), "sub-firstlast", "mattermost", "first.last")
	noErr(t, err)
	carol, bob, dave := e.console("carol", false), e.console("bob", false), e.console("dave", false)
	admin := e.console("alice", true)
	e.create(t, carol, "mine")
	e.addMembers(t, "mine", "sub-bob", "sub-firstlast", "sub-erin")

	all := map[string]string{"sub-carol": "sub-carol", "sub-bob": "sub-bob", "sub-firstlast": "first.last"}
	e.wantAnchors(t, "the owner", carol, all)
	e.wantAnchors(t, "a member", bob, nil)
	e.wantAnchors(t, "a non-member", dave, nil)
	e.wantAnchors(t, "an administrator who owns no home", admin, nil)
	e.addMembers(t, "mine", "sub-alice")
	e.wantAnchors(t, "an administrator who is a member", admin, nil)
	all["sub-alice"] = "sub-alice"

	// a person with a home of their own gets that home's members, none of the home they belong to
	e.create(t, bob, "bobs")
	e.wantAnchors(t, "a member with a home of their own", bob, map[string]string{"sub-bob": "sub-bob"})

	// the receiver of an offer is no owner yet; a halted home is still the owner's
	e.send(t, "POST", "/v1/homes/mine/handover", carol, `{"to":"dave"}`, http.StatusOK)
	e.wantAnchors(t, "the receiver of an offer", dave, nil)
	e.halted(t, "mine", "sub-dave")
	e.wantAnchors(t, "the owner of an offered and halted home", carol, all)

	// a retired home stays listed for its term and names nobody's anchor
	e.send(t, "POST", "/v1/homes/mine/retire", carol, "", http.StatusOK)
	e.wantAnchors(t, "the owner of a retired home", carol, nil)
}

// A person who reaches a home through its groups alone is on no member list: the owner gets no
// anchor for them, and they get nobody's.
func TestHomeListGivesNoAnchorsThroughAGroup(t *testing.T) {
	e := groupsEnv(t, nil)
	e.groups(t, groupsCall{path: ownerGroups, tok: e.console("carol", false), body: `{"add":["/teams/alpha"]}`, code: http.StatusOK})
	e.wantAnchors(t, "a person through a group", e.consoleIn("dave", "/teams/alpha", testrealm.MemberGroup), nil)
	e.wantAnchors(t, "the owner", e.console("carol", false), map[string]string{"sub-carol": "sub-carol"})
}

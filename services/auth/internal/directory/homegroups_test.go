package directory

// RT-6.61 (ADR-043): a home's Keycloak groups in a record of their own. A group grants a reader
// from the token's claim only, while it counts: on the operator's list, set under the home's
// present owner, in an open home. The bridge's answer adds the people of the groups who are also
// in the bus's member group, and fails closed.

import (
	"context"
	"encoding/json"
	"errors"
	"slices"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

func allow(t *testing.T, list string) *homegroups.Allowed {
	t.Helper()
	a, err := homegroups.Parse([]byte(list), "")
	if err != nil {
		t.Fatal(err)
	}
	return a
}

// realmPeople is a GroupReader: each path's people, already cut to the member group.
type realmPeople struct {
	people map[string][]string
	err    error
}

func (r *realmPeople) GroupMembers(_ context.Context, path string) ([]string, error) {
	if r.err != nil {
		return nil, r.err
	}
	return r.people[path], nil
}

// groupLab: the home teamhome of sub-owner with the direct member sub-direct and the groups
// /teams/alpha and "/Team Blue", set under sub-owner, and /teams/beta, which the operator does
// not allow.
func groupLab(t *testing.T) *Store {
	t.Helper()
	s, _ := open(t)
	s.UseHomeGroups(allow(t, "/teams/alpha\n/Team Blue\n/teams/gamma\n"), nil)
	if _, err := s.PutChannel(ctx(t), Channel{Name: "teamhome", Owner: "sub-owner", Members: []string{"sub-owner", "sub-direct"},
		Bindings: map[string]string{"mattermost": "teamhome"}}, 0); err != nil {
		t.Fatal(err)
	}
	at := time.Now().UTC()
	g := HomeGroups{Name: "teamhome", Groups: []HomeGroup{
		{Path: "/Team Blue", Owner: "sub-owner", By: "sub-owner", At: at},
		{Path: "/teams/alpha", Owner: "sub-owner", By: "sub-owner", At: at},
		{Path: "/teams/beta", Owner: "sub-owner", By: "sub-owner", At: at},
	}}
	if _, err := s.PutHomeGroups(ctx(t), g, 0); err != nil {
		t.Fatal(err)
	}
	return s
}

func reads(t *testing.T, s *Store, who Who) bool {
	t.Helper()
	got, err := s.MembershipsOf(ctx(t), who, []string{"teamhome"})
	if err != nil {
		t.Fatal(err)
	}
	return got["teamhome"]
}

func TestAGroupInTheClaimMakesAReaderOnlyWhileItCounts(t *testing.T) {
	s := groupLab(t)
	if !reads(t, s, Who{Sub: "sub-g", Claim: []string{"/teams/alpha"}}) || !reads(t, s, Who{Sub: "sub-g", Claim: []string{"/Team Blue"}}) {
		t.Fatal("a group member was refused")
	}
	for _, claim := range [][]string{nil, {"alpha"}, {"teams/alpha"}, {"/teams/alpha/sub"}, {"/teams"}, {"/teams/beta"}, {"/team blue"}} {
		if reads(t, s, Who{Sub: "sub-g", Claim: claim}) {
			t.Errorf("claim %q read the home", claim)
		}
	}
	// the Sphere and the operator's lists take the claim alike
	p := Persons{Store: s}
	if sp, err := p.SphereOf(ctx(t), Who{Sub: "sub-g", Claim: []string{"/teams/alpha"}}); err != nil || !slices.Equal(sp.Homes, []string{"teamhome"}) {
		t.Fatalf("sphere %v %v", sp.Homes, err)
	}
	if sp, _ := p.Sphere(ctx(t), "sub-g"); len(sp.Homes) != 0 {
		t.Fatalf("a sphere without the claim holds %v", sp.Homes)
	}
	if got, _ := p.ReadableOf(ctx(t), Who{Sub: "sub-g", Claim: []string{"/teams/alpha"}}); !slices.Equal(got, []string{"teamhome"}) {
		t.Fatalf("readable %v", got)
	}
	// a direct member stays a member without any group (ADR-043 point 9)
	if !reads(t, s, Who{Sub: "sub-direct"}) {
		t.Fatal("the direct member lost the home")
	}
}

func TestAGroupTheOperatorTakesOffTheListNoLongerCounts(t *testing.T) {
	s := groupLab(t)
	who := Who{Sub: "sub-g", Claim: []string{"/teams/alpha"}}
	s.UseHomeGroups(allow(t, "/Team Blue\n"), nil)
	if reads(t, s, who) {
		t.Fatal("a group off the list still counts")
	}
	s.UseHomeGroups(nil, nil)
	if reads(t, s, Who{Sub: "sub-g", Claim: []string{"/Team Blue"}}) {
		t.Fatal("without the setting a group counts")
	}
}

func TestAHandoverStopsTheGroupsAtOnce(t *testing.T) {
	s := groupLab(t)
	who := Who{Sub: "sub-g", Claim: []string{"/teams/alpha"}}
	c, rev, _, _ := s.Channel(ctx(t), "teamhome")
	c.Owner = "sub-new"
	if _, err := s.PutChannel(ctx(t), c, rev); err != nil {
		t.Fatal(err)
	}
	if reads(t, s, who) {
		t.Fatal("the groups of the previous owner still count")
	}
	g, grev, _, _ := s.HomeGroups(ctx(t), "teamhome")
	g.Groups[1].Owner, g.Groups[1].By = "sub-new", "sub-new" // the new owner confirms /teams/alpha
	if _, err := s.PutHomeGroups(ctx(t), g, grev); err != nil {
		t.Fatal(err)
	}
	if !reads(t, s, who) || reads(t, s, Who{Sub: "sub-g", Claim: []string{"/Team Blue"}}) {
		t.Fatal("only the confirmed group counts again")
	}
}

func TestAHaltedRetiredOrOfferedHomeGrantsNothingThroughGroups(t *testing.T) {
	for name, edit := range map[string]func(*Channel){
		"halted":  func(c *Channel) { c.Halt = &Halt{By: "sub-owner", At: time.Now()} },
		"retired": func(c *Channel) { c.Retired = &Retired{By: "sub-owner", At: time.Now()} },
		"offered": func(c *Channel) { c.Offer = &Offer{To: "sub-new", By: "sub-owner", At: time.Now()} },
	} {
		t.Run(name, func(t *testing.T) {
			s := groupLab(t)
			c, rev, _, _ := s.Channel(ctx(t), "teamhome")
			edit(&c)
			if _, err := s.PutChannel(ctx(t), c, rev); err != nil {
				t.Fatal(err)
			}
			if reads(t, s, Who{Sub: "sub-g", Claim: []string{"/teams/alpha"}}) {
				t.Fatal("a group granted")
			}
			sp, err := Persons{Store: s}.SphereOf(ctx(t), Who{Sub: "sub-g", Claim: []string{"/teams/alpha"}})
			if err != nil || len(sp.Homes) != 0 {
				t.Fatalf("sphere %v %v", sp.Homes, err)
			}
		})
	}
}

func TestTheBridgesAnswerAddsOnlyGroupPeopleAlsoInTheMemberGroup(t *testing.T) {
	s := groupLab(t)
	for _, sub := range []string{"sub-owner", "sub-direct", "sub-both", "sub-blue"} {
		if _, err := s.Login(ctx(t), sub, sub+".k", sub+".k"); err != nil {
			t.Fatal(err)
		}
	}
	// the realm's people are already cut to the member group (homegroups.Expander): sub-notmember,
	// in /teams/alpha but not in the member group, is not among them; /teams/beta is not allowed
	r := &realmPeople{people: map[string][]string{"/teams/alpha": {"sub-both", "sub-direct", "sub-nologin"},
		"/Team Blue": {"sub-blue"}, "/teams/beta": {"sub-beta"}}}
	s.UseHomeGroups(s.AllowedGroups(), r)
	got, err := s.MembersOf(ctx(t), "teamhome", "mattermost")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"sub-owner.k", "sub-direct.k", "sub-blue.k", "sub-both.k"} // a sub without an identity has no anchor
	if got.Owner != "sub-owner.k" || !slices.Equal(got.Members, want) || got.GroupsUnread {
		t.Fatalf("%+v, want members %v", got, want)
	}
}

func TestAFailedGroupReadKeepsTheDirectMembersAndSaysUnread(t *testing.T) {
	s := groupLab(t)
	for _, sub := range []string{"sub-owner", "sub-direct", "sub-both"} {
		if _, err := s.Login(ctx(t), sub, sub+".k", sub+".k"); err != nil {
			t.Fatal(err)
		}
	}
	direct := []string{"sub-owner.k", "sub-direct.k"}
	for name, r := range map[string]GroupReader{"no realm client": nil, "realm down": &realmPeople{err: errors.New("realm down")}} {
		s.UseHomeGroups(s.AllowedGroups(), r)
		got, err := s.MembersOf(ctx(t), "teamhome", "mattermost")
		if err != nil || !slices.Equal(got.Members, direct) || !got.GroupsUnread {
			t.Errorf("%s: %+v %v", name, got, err)
		}
	}
	// without allowed groups the answer is what it was before ADR-043
	s.UseHomeGroups(nil, &realmPeople{err: errors.New("never asked")})
	if got, err := s.MembersOf(ctx(t), "teamhome", "mattermost"); err != nil || got.GroupsUnread || !slices.Equal(got.Members, direct) {
		t.Fatalf("no groups: %+v %v", got, err)
	}
}

// An older login service never reads or writes a key it does not know: every channel write and
// listing of this one leaves homegroups.<home> as it is, and no listing of channels takes it for
// a channel. The channel record holds no field of the groups, so an older replica's rewrite of it
// drops nothing (ADR-043 point 11).
func TestChannelWritesNeverTouchTheGroupRecord(t *testing.T) {
	s := groupLab(t)
	_, before, _, _ := s.HomeGroups(ctx(t), "teamhome")
	c, rev, _, _ := s.Channel(ctx(t), "teamhome")
	c.Members = append(c.Members, "sub-more")
	c.Halt = &Halt{By: "sub-owner", At: time.Now()}
	if _, err := s.PutChannel(ctx(t), c, rev); err != nil {
		t.Fatal(err)
	}
	if err := s.SetChatID(ctx(t), "teamhome", "mattermost", "abcdefghijklmnopqrstuvwxyz"); err != nil {
		t.Fatal(err)
	}
	chs, err := s.ListChannels(ctx(t))
	if err != nil || len(chs) != 1 || chs[0].Name != "teamhome" {
		t.Fatalf("channels %+v %v", chs, err)
	}
	if _, after, _, _ := s.HomeGroups(ctx(t), "teamhome"); after != before {
		t.Fatalf("the group record moved from revision %d to %d", before, after)
	}
	raw, err := s.kv.Get(ctx(t), channelPrefix+"teamhome")
	if err != nil {
		t.Fatal(err)
	}
	var probe map[string]any
	if err := json.Unmarshal(raw.Value(), &probe); err != nil || probe["groups"] != nil {
		t.Fatalf("the channel record carries groups: %v %v", probe, err)
	}
}

func TestTheGroupRecordIsCheckedOnWrite(t *testing.T) {
	s, _ := open(t)
	at := time.Now()
	for name, g := range map[string]HomeGroups{
		"a bad path":  {Name: "h", Groups: []HomeGroup{{Path: "/a  b", Owner: "o", By: "o", At: at}}},
		"a bad owner": {Name: "h", Groups: []HomeGroup{{Path: "/a", Owner: "o.x", By: "o", At: at}}},
		"a bad home":  {Name: "H", Groups: nil},
		"too many":    {Name: "h", Groups: make([]HomeGroup, MaxHomeGroups+1)},
	} {
		if _, err := s.PutHomeGroups(ctx(t), g, 0); !errors.Is(err, ErrBadKey) {
			t.Errorf("%s: %v", name, err)
		}
	}
	g := HomeGroups{Name: "h", Groups: []HomeGroup{{Path: "/Team Blue", Owner: "o", By: "admin", At: at}}}
	rev, err := s.PutHomeGroups(ctx(t), g, 0)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := s.PutHomeGroups(ctx(t), g, 0); !errors.Is(err, ErrConflict) {
		t.Fatalf("a second create: %v", err)
	}
	if _, err := s.PutHomeGroups(ctx(t), g, rev+7); !errors.Is(err, ErrConflict) {
		t.Fatalf("a stale write: %v", err)
	}
	got, grev, ok, err := s.HomeGroups(ctx(t), "h")
	if err != nil || !ok || grev != rev || got.Groups[0].Path != "/Team Blue" {
		t.Fatalf("%+v %d %v %v", got, grev, ok, err)
	}
}

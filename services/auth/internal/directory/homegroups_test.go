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

// loginAll logs each sub in with the anchor sub+".k".
func loginAll(t *testing.T, s *Store, subs ...string) {
	t.Helper()
	for _, sub := range subs {
		_, err := s.Login(ctx(t), sub, sub+".k", sub+".k")
		must(t, err)
	}
}

// groupMember is a person of the group's claim.
func groupMember(claim ...string) Who { return Who{Sub: "sub-g", Claim: claim} }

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
	want(t, reads(t, s, groupMember("/teams/alpha")), "a group member was refused")
	want(t, reads(t, s, groupMember("/Team Blue")), "a group member was refused")
	for _, claim := range [][]string{nil, {"alpha"}, {"teams/alpha"}, {"/teams/alpha/sub"}, {"/teams"}, {"/teams/beta"}, {"/team blue"}} {
		want(t, !reads(t, s, groupMember(claim...)), "claim %q read the home", claim)
	}
	// a direct member stays a member without any group (ADR-043 point 9)
	want(t, reads(t, s, Who{Sub: "sub-direct"}), "the direct member lost the home")
}

func TestTheSphereAndTheOperatorsListsTakeTheClaimAlike(t *testing.T) {
	s := groupLab(t)
	p := Persons{Store: s}
	sp, err := p.SphereOf(ctx(t), groupMember("/teams/alpha"))
	must(t, err)
	want(t, slices.Equal(sp.Homes, []string{"teamhome"}), "sphere %v", sp.Homes)
	sp, _ = p.Sphere(ctx(t), "sub-g")
	want(t, len(sp.Homes) == 0, "a sphere without the claim holds %v", sp.Homes)
	got, _ := p.ReadableOf(ctx(t), groupMember("/teams/alpha"))
	want(t, slices.Equal(got, []string{"teamhome"}), "readable %v", got)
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

// wantNoGrant checks that a home edited by edit grants nothing through its group.
func wantNoGrant(t *testing.T, edit func(*Channel)) {
	t.Helper()
	s := groupLab(t)
	c, rev, _, _ := s.Channel(ctx(t), "teamhome")
	edit(&c)
	_, err := s.PutChannel(ctx(t), c, rev)
	must(t, err)
	want(t, !reads(t, s, groupMember("/teams/alpha")), "a group granted")
	sp, err := Persons{Store: s}.SphereOf(ctx(t), groupMember("/teams/alpha"))
	must(t, err)
	want(t, len(sp.Homes) == 0, "sphere %v", sp.Homes)
}

func TestAHaltedRetiredOrOfferedHomeGrantsNothingThroughGroups(t *testing.T) {
	for name, edit := range map[string]func(*Channel){
		"halted":  func(c *Channel) { c.Halt = &Halt{By: "sub-owner", At: time.Now()} },
		"retired": func(c *Channel) { c.Retired = &Retired{By: "sub-owner", At: time.Now()} },
		"offered": func(c *Channel) { c.Offer = &Offer{To: "sub-new", By: "sub-owner", At: time.Now()} },
	} {
		t.Run(name, func(t *testing.T) { wantNoGrant(t, edit) })
	}
}

// homeMembers is the bridge's answer for teamhome.
func homeMembers(t *testing.T, s *Store) HomeMembers {
	t.Helper()
	got, err := s.MembersOf(ctx(t), "teamhome", "mattermost")
	must(t, err)
	return got
}

func TestTheBridgesAnswerAddsOnlyGroupPeopleAlsoInTheMemberGroup(t *testing.T) {
	s := groupLab(t)
	loginAll(t, s, "sub-owner", "sub-direct", "sub-both", "sub-blue")
	// the realm's people are already cut to the member group (homegroups.Expander): sub-notmember,
	// in /teams/alpha but not in the member group, is not among them; /teams/beta is not allowed
	r := &realmPeople{people: map[string][]string{"/teams/alpha": {"sub-both", "sub-direct", "sub-nologin"},
		"/Team Blue": {"sub-blue"}, "/teams/beta": {"sub-beta"}}}
	s.UseHomeGroups(s.AllowedGroups(), r)
	got := homeMembers(t, s)
	members := []string{"sub-owner.k", "sub-direct.k", "sub-blue.k", "sub-both.k"} // a sub without an identity has no anchor
	want(t, got.Owner == "sub-owner.k", "owner %q", got.Owner)
	want(t, slices.Equal(got.Members, members), "members %v, want %v", got.Members, members)
	want(t, !got.GroupsUnread, "groups unread")
}

// wantUnread checks that a failed read through r keeps the direct members and says unread.
func wantUnread(t *testing.T, s *Store, r GroupReader, direct []string) {
	t.Helper()
	s.UseHomeGroups(s.AllowedGroups(), r)
	got := homeMembers(t, s)
	want(t, slices.Equal(got.Members, direct), "members %v, want %v", got.Members, direct)
	want(t, got.GroupsUnread, "groups not said unread")
}

func TestAFailedGroupReadKeepsTheDirectMembersAndSaysUnread(t *testing.T) {
	s := groupLab(t)
	loginAll(t, s, "sub-owner", "sub-direct", "sub-both")
	direct := []string{"sub-owner.k", "sub-direct.k"}
	t.Run("no realm client", func(t *testing.T) { wantUnread(t, s, nil, direct) })
	t.Run("realm down", func(t *testing.T) { wantUnread(t, s, &realmPeople{err: errors.New("realm down")}, direct) })
	// without allowed groups the answer is what it was before ADR-043
	s.UseHomeGroups(nil, &realmPeople{err: errors.New("never asked")})
	got := homeMembers(t, s)
	want(t, !got.GroupsUnread, "no groups: unread")
	want(t, slices.Equal(got.Members, direct), "no groups: %v", got.Members)
}

// touchChannel writes the channel record as the bridge and the owner do.
func touchChannel(t *testing.T, s *Store) {
	t.Helper()
	c, rev, _, _ := s.Channel(ctx(t), "teamhome")
	c.Members = append(c.Members, "sub-more")
	c.Halt = &Halt{By: "sub-owner", At: time.Now()}
	_, err := s.PutChannel(ctx(t), c, rev)
	must(t, err)
	must(t, s.SetChatID(ctx(t), "teamhome", "mattermost", "abcdefghijklmnopqrstuvwxyz"))
}

// An older login service never reads or writes a key it does not know: every channel write and
// listing of this one leaves homegroups.<home> as it is, and no listing of channels takes it for
// a channel. The channel record holds no field of the groups, so an older replica's rewrite of it
// drops nothing (ADR-043 point 11).
func TestChannelWritesNeverTouchTheGroupRecord(t *testing.T) {
	s := groupLab(t)
	_, before, _, _ := s.HomeGroups(ctx(t), "teamhome")
	touchChannel(t, s)
	chs, err := s.ListChannels(ctx(t))
	must(t, err)
	if len(chs) != 1 {
		t.Fatalf("channels %+v", chs)
	}
	want(t, chs[0].Name == "teamhome", "channels %+v", chs)
	_, after, _, _ := s.HomeGroups(ctx(t), "teamhome")
	want(t, after == before, "the group record moved from revision %d to %d", before, after)
	raw, err := s.kv.Get(ctx(t), channelPrefix+"teamhome")
	must(t, err)
	var probe map[string]any
	must(t, json.Unmarshal(raw.Value(), &probe))
	want(t, probe["groups"] == nil, "the channel record carries groups: %v", probe)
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
		_, err := s.PutHomeGroups(ctx(t), g, 0)
		want(t, errors.Is(err, ErrBadKey), "%s: %v", name, err)
	}
}

func TestAGroupRecordIsCreatedOnceAndWrittenAtItsRevision(t *testing.T) {
	s, _ := open(t)
	g := HomeGroups{Name: "h", Groups: []HomeGroup{{Path: "/Team Blue", Owner: "o", By: "admin", At: time.Now()}}}
	rev, err := s.PutHomeGroups(ctx(t), g, 0)
	must(t, err)
	_, err = s.PutHomeGroups(ctx(t), g, 0)
	want(t, errors.Is(err, ErrConflict), "a second create: %v", err)
	_, err = s.PutHomeGroups(ctx(t), g, rev+7)
	want(t, errors.Is(err, ErrConflict), "a stale write: %v", err)
	got, grev, ok, err := s.HomeGroups(ctx(t), "h")
	must(t, err)
	want(t, ok && grev == rev, "%d %v", grev, ok)
	if len(got.Groups) != 1 {
		t.Fatalf("%+v", got)
	}
	want(t, got.Groups[0].Path == "/Team Blue", "%+v", got)
}

// slowPeople is a GroupReader that answers only once its context ends: a realm that hangs.
type slowPeople struct{}

func (slowPeople) GroupMembers(ctx context.Context, _ string) ([]string, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}

// membersWithin is the bridge's answer under the members request's own 5 s, and how long it took.
func membersWithin(t *testing.T, s *Store) (HomeMembers, time.Duration) {
	t.Helper()
	rctx, cancel := context.WithTimeout(ctx(t), 5*time.Second)
	defer cancel()
	start := time.Now()
	got, err := s.MembersOf(rctx, "teamhome", "mattermost")
	must(t, err)
	return got, time.Since(start)
}

// RT-6.61 step 7: a realm that hangs costs the answer only the group read's own deadline, so the
// direct members reach the bridge well within its 5 s.
func TestAHangingRealmStillLetsTheDirectMembersThroughInTime(t *testing.T) {
	s := groupLab(t)
	loginAll(t, s, "sub-owner", "sub-direct")
	s.UseHomeGroups(s.AllowedGroups(), slowPeople{})
	got, took := membersWithin(t, s)
	want(t, took < 2500*time.Millisecond, "the answer took %v", took)
	want(t, slices.Equal(got.Members, []string{"sub-owner.k", "sub-direct.k"}), "members %v", got.Members)
	want(t, got.GroupsUnread, "groups not said unread")
}

// #247: a record of another kind pushed onto a home's group key is refused by its unknown fields,
// and a listing skips it.
func TestAHomeGroupRecordOfAnotherKindIsRefused(t *testing.T) {
	s := groupLab(t)
	pushed := `{"name":"teamhome","groups":[],"sub":"sub-a","anchor":"anc","iat":2}`
	_, err := s.kv.Put(ctx(t), homeGroupsPrefix+"teamhome", []byte(pushed))
	must(t, err)
	g, _, _, err := s.HomeGroups(ctx(t), "teamhome")
	want(t, errors.Is(err, ErrUnreadableGroups) && g.Name == "", "a record of another kind was read: %+v, %v", g, err)
	recs, err := s.listHomeGroups(ctx(t))
	want(t, err == nil && len(recs) == 0, "the listing: %v, %v", recs, err)
}

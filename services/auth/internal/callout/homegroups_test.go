package callout

// RT-6.61 (ADR-043): a home's Keycloak group grants an agent's credential and a member's sphere
// from the group claim of the token presented at that issue, while the group counts, and nothing
// more: no answer subject for an agent that does not trust the person, no trust. Through the real
// server, with the real directory.

import (
	"context"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// lateChannels is the directory as the lab's Channels, set once the lab's server runs.
type lateChannels struct{ d *directory.Channels }

func (l lateChannels) Memberships(ctx context.Context, user string, chs []string) (map[string]bool, error) {
	return l.d.Memberships(ctx, user, chs)
}

func (l lateChannels) MembershipsFor(ctx context.Context, user, sub string, chs []string) (map[string]bool, error) {
	return l.d.MembershipsFor(ctx, user, sub, chs)
}

func (l lateChannels) MembershipsOf(ctx context.Context, who directory.Who, chs []string) (map[string]bool, error) {
	return l.d.MembershipsOf(ctx, who, chs)
}

func allowedGroups(t *testing.T, list string) *homegroups.Allowed {
	t.Helper()
	a, err := homegroups.Parse([]byte(list), "")
	if err != nil {
		t.Fatal(err)
	}
	return a
}

// groupAgentLab: the directory answers the agents' channels; carol's home teamhome names the
// allowed group /teams/alpha and the group /teams/beta, which the operator does not allow.
func groupAgentLab(t *testing.T) (*lab, *directory.Store) {
	t.Helper()
	dc := &directory.Channels{}
	l := newLabCfg(t, func(Channels) Channels { return lateChannels{dc} }, 0, nil)
	nc, _ := l.admin()
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	dir, err := directory.Open(ctx5(t), js, "", false)
	if err != nil {
		t.Fatal(err)
	}
	dc.Store = dir
	a := allowedGroups(t, "/teams/alpha\n")
	dir.UseHomeGroups(a, nil)
	l.svc.SetHomeGroups(a)
	if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "teamhome", Owner: "sub-carol", Members: []string{"sub-carol"}}, 0); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC()
	if _, err := dir.PutHomeGroups(ctx5(t), directory.HomeGroups{Name: "teamhome", Groups: []directory.HomeGroup{
		{Path: "/teams/alpha", Owner: "sub-carol", By: "sub-carol", At: now},
		{Path: "/teams/beta", Owner: "sub-carol", By: "sub-carol", At: now},
	}}, 0); err != nil {
		t.Fatal(err)
	}
	return l, dir
}

func inGroups(groups ...string) func(jwt.MapClaims) {
	return func(c jwt.MapClaims) { c["groups"] = append([]string{testrealm.MemberGroup}, groups...) }
}

func TestAnAgentGetsAHomeThroughItsTokensGroupWhileItCounts(t *testing.T) {
	l, dir := groupAgentLab(t)
	login := func(groups ...string) error {
		_, err := l.connect("dave", l.realm.Token("dave", inGroups(groups...)), Hello{Home: "teamhome"}, nil)
		return err
	}
	if err := login("/teams/alpha"); err != nil {
		t.Fatalf("through the group: %v", err)
	}
	for _, claim := range [][]string{nil, {"alpha"}, {"teams/alpha"}, {"/teams/alpha/sub"}, {"/teams/beta"}} {
		if err := login(claim...); err == nil {
			t.Errorf("claim %q got the home", claim)
		}
	}
	// a handover stops the groups at once: they were set under carol
	c, rev, _, _ := dir.Channel(ctx5(t), "teamhome")
	c.Owner = "sub-erin"
	if _, err := dir.PutChannel(ctx5(t), c, rev); err != nil {
		t.Fatal(err)
	}
	if err := login("/teams/alpha"); err == nil {
		t.Fatal("the previous owner's group still grants")
	}
	// a halt grants nothing through groups either, also once the owner set them anew
	g, grev, _, _ := dir.HomeGroups(ctx5(t), "teamhome")
	g.Groups[0].Owner = "sub-erin"
	if _, err := dir.PutHomeGroups(ctx5(t), g, grev); err != nil {
		t.Fatal(err)
	}
	if err := login("/teams/alpha"); err != nil {
		t.Fatalf("the new owner's group: %v", err)
	}
	c, rev, _, _ = dir.Channel(ctx5(t), "teamhome")
	c.Halt = &directory.Halt{By: "sub-erin", At: time.Now()}
	if _, err := dir.PutChannel(ctx5(t), c, rev); err != nil {
		t.Fatal(err)
	}
	if err := login("/teams/alpha"); err == nil {
		t.Fatal("a halted home granted through its group")
	}
}

// groupMemberLab is memberAnswerLab with grouphome of x, whose group /teams/alpha ann's token
// carries, and agent-x3 of x there, which does not trust ann.
func groupMemberLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := memberAnswerLab(t)
	a := allowedGroups(t, "/teams/alpha\n")
	dir.UseHomeGroups(a, nil)
	c.svc.SetHomeGroups(a)
	if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "grouphome", Owner: "sub-x", Members: []string{"sub-x"}}, 0); err != nil {
		t.Fatal(err)
	}
	if _, err := dir.PutHomeGroups(ctx5(t), directory.HomeGroups{Name: "grouphome", Groups: []directory.HomeGroup{
		{Path: "/teams/alpha", Owner: "sub-x", By: "sub-x", At: time.Now().UTC()}}}, 0); err != nil {
		t.Fatal(err)
	}
	exp := time.Now().Add(Lifetime).Unix()
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-x3", Owner: "x.k", Channels: []string{"grouphome"},
		Home: "grouphome", Exp: exp, Iat: 5}); err != nil {
		t.Fatal(err)
	}
	return c, dir
}

// ADR-043 point 8: in a home only through a group, ann reads it as a member does, and gets no
// answer subject there, since its agent does not trust her; the trust index opens nothing to her.
func TestAGroupMemberReadsTheHomeButGetsNoAnswerRightOrTrust(t *testing.T) {
	c, dir := groupMemberLab(t)
	key := newHost()
	a, err := c.reader(c.memberTok(func(m jwt.MapClaims) { m["groups"] = []string{testrealm.MemberGroup, "/teams/alpha"} }), MemberReadKind, key)
	if err != nil {
		t.Fatal(err)
	}
	login := loginToken(key)
	gi := c.info("GOALS", consumers.PersonGoalsName("person-ann~k", login))
	if gi == nil || !slices.Contains(gi.Config.FilterSubjects, "goals.grouphome.v1") {
		t.Fatalf("the group's home is not in her sphere: %+v", gi)
	}
	pres, _ := consumers.PersonConsumerNames("person-ann~k", login)
	pi := c.info("PRESENCE", pres)
	if pi == nil || !slices.Contains(pi.Config.FilterSubjects, "presence.x~k.agent-x3") {
		t.Fatalf("the group home's agent is not in her sphere: %+v", pi)
	}
	deniedEach(t, a, []string{"bus.ans.grouphome.ann~k", "bus.remark.grouphome.ann~k", "trust.grouphome.ann~k"})
	if !c.published(t, a, "bus.ans.memberhome.ann~k", answerBody(0)) {
		t.Error("her answer right of ADR-035 changed")
	}
	p := directory.Persons{Store: dir}
	for name, read := range map[string]func(context.Context, string) ([]string, error){
		"answerable": p.Answerable, "trust homes": p.TrustHomes} {
		got, err := read(ctx5(t), "sub-ann")
		if err != nil || slices.Contains(got, "grouphome") {
			t.Errorf("%s: %v %v", name, got, err)
		}
	}
	// without the group in her token, her sphere has no such home
	if sp, err := p.Sphere(ctx5(t), "sub-ann"); err != nil || slices.Contains(sp.Homes, "grouphome") {
		t.Fatalf("a sphere without the claim: %v %v", sp.Homes, err)
	}
}

// The short-name warning: only while groups are allowed, only for a claim with entries and none
// a full path, once an hour per identity.
func TestTheShortNameWarningNeedsAClaimWithGroups(t *testing.T) {
	l := newLab(t)
	count := func() int { return strings.Count(l.logs.String(), "group claim without full paths") }
	l.svc.hintShortNames(token.Identity{Subject: "sub-a", Groups: []string{"bus-members", "alpha"}})
	if count() != 0 {
		t.Fatal("a warning while no group is allowed")
	}
	l.svc.SetHomeGroups(allowedGroups(t, "/teams/alpha\n"))
	l.svc.hintShortNames(token.Identity{Subject: "sub-a"})
	l.svc.hintShortNames(token.Identity{Subject: "sub-a", Groups: []string{}})
	if count() != 0 {
		t.Fatal("an empty claim warned")
	}
	l.svc.hintShortNames(token.Identity{Subject: "sub-a", Groups: []string{"bus-members", "/teams/alpha"}})
	if count() != 0 {
		t.Fatal("a claim with a full path warned")
	}
	l.svc.hintShortNames(token.Identity{Subject: "sub-a", Groups: []string{"bus-members", "alpha"}})
	l.svc.hintShortNames(token.Identity{Subject: "sub-a", Groups: []string{"bus-members", "alpha"}})
	if count() != 1 {
		t.Fatalf("%d warnings for short names, want one", count())
	}
}

// The member refresh reads a sphere without a token: with home groups on, only with the claim of a
// live credential this replica issued, never a stored or an expired one.
func TestTheMemberRefreshTakesOnlyALiveCredentialsClaim(t *testing.T) {
	l := newLab(t)
	ml := consumers.MemberLogin{Person: "person-ann~k", Login: "login1", Sub: "sub-ann"}
	if who, ok := l.svc.refreshWho(ml); !ok || who.Sub != "sub-ann" || who.Claim != nil {
		t.Fatalf("without groups: %+v %v", who, ok)
	}
	l.svc.SetHomeGroups(allowedGroups(t, "/teams/alpha\n"))
	if _, ok := l.svc.refreshWho(ml); ok {
		t.Fatal("a login of another replica refreshed without its claim")
	}
	l.svc.members.claims.note("login1", []string{"/teams/alpha"}, time.Now().Add(time.Minute).Unix())
	if who, ok := l.svc.refreshWho(ml); !ok || !slices.Equal(who.Claim, []string{"/teams/alpha"}) {
		t.Fatalf("a live claim: %+v %v", who, ok)
	}
	l.svc.members.claims.note("login1", []string{"/teams/alpha"}, time.Now().Add(-time.Second).Unix())
	if _, ok := l.svc.refreshWho(ml); ok {
		t.Fatal("an expired credential's claim was taken")
	}
}

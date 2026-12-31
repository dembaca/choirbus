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
	"github.com/nats-io/nats.go"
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

// groupLogin is dave's login into teamhome with the groups in his token.
func groupLogin(l *lab, groups ...string) error {
	_, err := l.connect("dave", l.realm.Token("dave", inGroups(groups...)), Hello{Home: "teamhome"}, nil)
	return err
}

func TestAnAgentGetsAHomeThroughItsTokensGroupWhileItCounts(t *testing.T) {
	l, _ := groupAgentLab(t)
	must(t, groupLogin(l, "/teams/alpha"))
	for _, claim := range [][]string{nil, {"alpha"}, {"teams/alpha"}, {"/teams/alpha/sub"}, {"/teams/beta"}} {
		want(t, groupLogin(l, claim...) != nil, "claim %q got the home", claim)
	}
}

// handOver gives teamhome to sub-erin.
func handOver(t *testing.T, dir *directory.Store) {
	t.Helper()
	c, rev, _, _ := dir.Channel(ctx5(t), "teamhome")
	c.Owner = "sub-erin"
	_, err := dir.PutChannel(ctx5(t), c, rev)
	must(t, err)
}

// confirmFirstGroup is the new owner setting the first group anew.
func confirmFirstGroup(t *testing.T, dir *directory.Store) {
	t.Helper()
	g, grev, _, _ := dir.HomeGroups(ctx5(t), "teamhome")
	g.Groups[0].Owner = "sub-erin"
	_, err := dir.PutHomeGroups(ctx5(t), g, grev)
	must(t, err)
}

func TestAHandoverStopsTheGroupsOfTheAgentsHomeAtOnce(t *testing.T) {
	l, dir := groupAgentLab(t)
	// a handover stops the groups at once: they were set under carol
	handOver(t, dir)
	want(t, groupLogin(l, "/teams/alpha") != nil, "the previous owner's group still grants")
	confirmFirstGroup(t, dir)
	must(t, groupLogin(l, "/teams/alpha"))
}

func TestAHaltGrantsNothingThroughGroupsEitherOnceTheOwnerSetThemAnew(t *testing.T) {
	l, dir := groupAgentLab(t)
	handOver(t, dir)
	confirmFirstGroup(t, dir)
	c, rev, _, _ := dir.Channel(ctx5(t), "teamhome")
	c.Halt = &directory.Halt{By: "sub-erin", At: time.Now()}
	_, err := dir.PutChannel(ctx5(t), c, rev)
	must(t, err)
	want(t, groupLogin(l, "/teams/alpha") != nil, "a halted home granted through its group")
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

// wantFilter checks that the consumer filters the subject.
func wantFilter(t *testing.T, info *nats.ConsumerInfo, subject string) {
	t.Helper()
	if info == nil {
		t.Fatalf("no consumer for %s", subject)
	}
	want(t, slices.Contains(info.Config.FilterSubjects, subject), "%s not in her sphere: %+v", subject, info)
}

// ADR-043 point 8: in a home only through a group, ann reads it as a member does, and gets no
// answer subject there, since its agent does not trust her; the trust index opens nothing to her.
func TestAGroupMemberReadsTheHomeButGetsNoAnswerRightOrTrust(t *testing.T) {
	c, _ := groupMemberLab(t)
	key := newHost()
	a, err := c.reader(c.memberTok(func(m jwt.MapClaims) { m["groups"] = []string{testrealm.MemberGroup, "/teams/alpha"} }), MemberReadKind, key)
	must(t, err)
	login := loginToken(key)
	wantFilter(t, c.info("GOALS", consumers.PersonGoalsName("person-ann~k", login)), "goals.grouphome.v1")
	pres, _ := consumers.PersonConsumerNames("person-ann~k", login)
	wantFilter(t, c.info("PRESENCE", pres), "presence.x~k.agent-x3")
	deniedEach(t, a, []string{"bus.ans.grouphome.ann~k", "bus.note.grouphome.ann~k", "trust.grouphome.ann~k"})
	want(t, c.published(t, a, "bus.ans.memberhome.ann~k", answerBody(0)), "her answer right of ADR-035 changed")
}

// A group's home is not answerable and no home of her agents. From 0.134.0 it is a home of her
// trust right (RT-6.52 step 10a), with the claim alone.
func TestAGroupHomeIsNotAnswerableButATrustHomeOfAGroupMemberByTheClaim(t *testing.T) {
	_, dir := groupMemberLab(t)
	p := directory.Persons{Store: dir}
	for name, read := range map[string]func(context.Context, string) ([]string, error){
		"answerable": p.Answerable, "the homes of her agents": p.TrustHomes} {
		got, err := read(ctx5(t), "sub-ann")
		must(t, err)
		want(t, !slices.Contains(got, "grouphome"), "%s: %v", name, got)
	}
	got, _, err := p.TrustHomesOf(ctx5(t), directory.Who{Sub: "sub-ann", Claim: []string{"/teams/alpha"}})
	must(t, err)
	want(t, slices.Contains(got, "grouphome"), "trust homes with the claim: %v", got)
	got, _, err = p.TrustHomesOf(ctx5(t), directory.Who{Sub: "sub-ann"})
	must(t, err)
	want(t, !slices.Contains(got, "grouphome"), "trust homes without the claim: %v", got)
	// without the group in her token, her sphere has no such home
	sp, err := p.Sphere(ctx5(t), "sub-ann")
	must(t, err)
	want(t, !slices.Contains(sp.Homes, "grouphome"), "a sphere without the claim: %v", sp.Homes)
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
	who, ok := l.svc.refreshWho(ml)
	want(t, ok, "without groups: not refreshed")
	want(t, who.Sub == "sub-ann", "without groups: %+v", who)
	want(t, who.Claim == nil, "without groups: %+v", who)
	l.svc.SetHomeGroups(allowedGroups(t, "/teams/alpha\n"))
	_, ok = l.svc.refreshWho(ml)
	want(t, !ok, "a login of another replica refreshed without its claim")
	l.svc.members.claims.note("login1", liveClaim("sub-ann", time.Minute))
	who, ok = l.svc.refreshWho(ml)
	want(t, ok, "a live claim: not refreshed")
	want(t, slices.Equal(who.Claim, []string{"/teams/alpha"}), "a live claim: %+v", who)
	l.svc.members.claims.note("login1", liveClaim("sub-ann", -time.Second))
	_, ok = l.svc.refreshWho(ml)
	want(t, !ok, "an expired credential's claim was taken")
}

// RT-6.61: the member refresh takes a claim only for the `sub` it was issued to, never for another
// person whose login key happens to be the same.
func TestAClaimNotedForOneSubIsNotTakenForAnother(t *testing.T) {
	l := newLab(t)
	l.svc.SetHomeGroups(allowedGroups(t, "/teams/alpha\n"))
	l.svc.members.claims.note("login1", liveClaim("sub-ann", time.Minute))
	_, ok := l.svc.refreshWho(consumers.MemberLogin{Person: "person-bob~k", Login: "login1", Sub: "sub-bob"})
	want(t, !ok, "a claim noted for another sub was taken")
	who, ok := l.svc.refreshWho(consumers.MemberLogin{Person: "person-ann~k", Login: "login1", Sub: "sub-ann"})
	want(t, ok && who.Sub == "sub-ann", "the claim's own sub: %v %+v", ok, who)
}

// liveClaim is the claim /teams/alpha issued to sub, ending in d.
func liveClaim(sub string, d time.Duration) claimed {
	return claimed{sub: sub, claim: []string{"/teams/alpha"}, until: time.Now().Add(d).Unix()}
}

package callout

// RT-6.52 step 10a from 0.134.0 (the amendment of 2026-12-31 to ADR-024): the trust right also
// covers the open homes a person owns or belongs to, a group's home by the token's claim
// included; it is read at every issue, bounded at directory.TrustHomesMax with the homes of the
// person's agents first, and a credential at that bound is issued and taken by the real server.

import (
	"context"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats-server/v2/server"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

func TestAMemberRemovedFromAHomeHasNoTrustRightThereInTheNextCredential(t *testing.T) {
	c, dir := trustLab(t)
	key := newHost()
	tok := c.consoleToken("ann", nil)
	a, err := c.operator(tok, key)
	must(t, err)
	want(t, c.publishedTrust(t, a, "trust.memberhome.ann~k"), "a member was refused")
	ch, rev, _, err := dir.Channel(ctx5(t), "memberhome")
	must(t, err)
	ch.Members = nil
	_, err = dir.PutChannel(ctx5(t), ch, rev)
	must(t, err)
	got := trustSubjects(c.personClaimsAt(t, key, tok, time.Now()))
	want(t, !slices.Contains(got, "trust.memberhome.ann~k") && slices.Contains(got, "trust.annhome.ann~k"),
		"after the removal the next credential holds %v", got)
	b, err := c.operator(c.consoleToken("ann", nil), newHost())
	must(t, err)
	want(t, !c.publishedTrust(t, b, "trust.memberhome.ann~k"), "removed, she still published there")
	want(t, c.publishedTrust(t, b, "trust.annhome.ann~k"), "her agent's home was lost with it")
}

// A home the token's group claim gives is a home of the trust right, for an operator's login and
// for the send-only one, only with the claim; a halted one gives nothing.
func TestAGroupsHomeGivesTheTrustRightByTheTokensClaimOnly(t *testing.T) {
	c, dir := groupMemberLab(t)
	for name, groups := range map[string][]string{
		"an operator":       {operators, testrealm.MemberGroup},
		"a send-only login": {testrealm.MemberGroup},
	} {
		with := c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = append(slices.Clone(groups), "/teams/alpha") })
		a, err := c.operator(with, newHost())
		must(t, err)
		want(t, c.publishedTrust(t, a, "trust.grouphome.ann~k"), "%s with the claim was refused in the group's home", name)
		want(t, !c.publishedTrust(t, a, "trust.grouphome.x~k"), "%s published under the owner's anchor", name)
		without := c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = append(slices.Clone(groups), "/teams/beta") })
		b, err := c.operator(without, newHost())
		must(t, err)
		want(t, !c.publishedTrust(t, b, "trust.grouphome.ann~k"), "%s without the claim published in the group's home", name)
	}
	ch, rev, _, err := dir.Channel(ctx5(t), "grouphome")
	must(t, err)
	ch.Halt = &directory.Halt{By: "sub-x", At: time.Now()}
	_, err = dir.PutChannel(ctx5(t), ch, rev)
	must(t, err)
	tok := c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = []string{operators, testrealm.MemberGroup, "/teams/alpha"} })
	got := trustSubjects(c.personClaimsAt(t, newHost(), tok, time.Now()))
	want(t, !slices.Contains(got, "trust.grouphome.ann~k"), "a halted group home: %v", got)
}

// agentHomesOnly is a directory that offers PersonTrustHomes alone.
type agentHomesOnly struct{ p directory.Persons }

func (a agentHomesOnly) TrustHomes(ctx context.Context, sub string) ([]string, error) {
	return a.p.TrustHomes(ctx, sub)
}

// A directory that offers only the homes of a person's agents gives those alone; the real one
// gives the homes they own or belong to as well, after them.
func TestTheTrustRightsHomesComeFromTheWiderListWhereTheDirectoryOffersIt(t *testing.T) {
	_, dir := trustLab(t)
	p := directory.Persons{Store: dir}
	who := directory.Who{Sub: "sub-ann"}
	got, cut, err := trustHomesOf(ctx5(t), agentHomesOnly{p}, who)
	must(t, err)
	want(t, slices.Equal(got, []string{"annhome"}) && !cut, "the agents' homes alone: %v, cut %v", got, cut)
	got, cut, err = trustHomesOf(ctx5(t), p, who)
	must(t, err)
	want(t, slices.Equal(got, []string{"annhome", "memberhome", "pubmember"}) && !cut, "the wider list: %v, cut %v", got, cut)
}

// The bound through the real server, at the largest a credential gets: a person with the longest
// anchor, an agent of theirs in TrustHomesMax homes with the longest names (an answer, a remark
// and a trust subject each), and three more homes of their own with no agent, which sort first by
// name and still get no right, since the agents' homes come first. The login service's answer
// carries the user JWT inside the response JWT in one message, so the bound is the server's
// payload limit.
func TestACredentialAtTheTrustHomesBoundIsIssuedAndTakenByTheServer(t *testing.T) {
	c, dir := trustLab(t)
	anchor := "l" + strings.Repeat("o", 63)
	id, err := dir.Login(ctx5(t), "sub-long", anchor, anchor)
	must(t, err)
	want(t, id.Anchor == anchor, "anchor %q", id.Anchor)
	exp := time.Now().Add(Lifetime).Unix()
	var agentHomes, spare []string
	for i := range directory.TrustHomesMax {
		home := fmt.Sprintf("h%02d", i) + strings.Repeat("x", 61)
		agentHomes = append(agentHomes, home)
		must(t, dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: fmt.Sprintf("agent-long%02d", i), Owner: anchor,
			Channels: []string{home}, Home: home, Exp: exp}))
	}
	for i := range 3 {
		home := fmt.Sprintf("a%02d", i) + strings.Repeat("x", 61)
		spare = append(spare, home)
		_, err := dir.PutChannel(ctx5(t), directory.Channel{Name: home, Owner: "sub-long"}, 0)
		must(t, err)
	}
	key := newHost()
	tok := c.consoleToken("long", nil)
	seen := len(c.logs.String())
	a, err := c.operator(tok, key)
	if err != nil {
		t.Fatalf("a credential at the bound was not taken by the server: %v", err)
	}
	for _, home := range []string{agentHomes[0], agentHomes[len(agentHomes)-1]} {
		want(t, c.publishedTrust(t, a, "trust."+home+"."+anchor), "publish in %s was refused", home)
	}
	for _, home := range spare {
		want(t, !c.publishedTrust(t, a, "trust."+home+"."+anchor), "a home beyond the bound got the right: %s", home)
	}
	want(t, strings.Contains(c.logs.String()[seen:], "trust homes cut"), "the log does not say the list was cut")

	userJWT := c.userJWT(t, key, tok)
	uc := c.personClaimsAt(t, key, tok, time.Now())
	trust := trustSubjects(uc)
	want(t, len(trust) == directory.TrustHomesMax, "%d trust subjects", len(trust))
	t.Logf("user JWT at the bound: %d bytes, %d publish subjects (%d of them trust subjects)",
		len(userJWT), len(uc.Permissions.Pub.Allow), len(trust))
	// the response JWT wraps the user JWT base64-encoded once more: four thirds of it and its own claims
	if wrapped := len(userJWT)*4/3 + 2048; wrapped >= server.MAX_PAYLOAD_SIZE/8 {
		t.Fatalf("the answer of about %d bytes is no longer far below the server's payload limit of %d", wrapped, server.MAX_PAYLOAD_SIZE)
	}
}

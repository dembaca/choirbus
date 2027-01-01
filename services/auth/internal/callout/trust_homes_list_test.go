package callout

// RT-6.50 step 4, RT-6.52 step 10a: `trust_homes` of the admin API's `GET /v1/my-agents` names the
// homes the same person's credential names for the trust right, read by one rule (TrustHomes)
// from the same token. The list is no right.

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/admin"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

// adminOver is the admin API over the lab's directory, wired as the app wires it: the console's
// verifier of the person's credential and the callout's rule for the list. name's chat account is
// bound to its identity, as the admin API's login rule asks of a console person.
func adminOver(t *testing.T, c *cl, dir *directory.Store, name string) *httptest.Server {
	t.Helper()
	_, err := dir.ClaimFreeAccount(ctx5(t), "sub-"+name, "mattermost", name)
	must(t, err)
	p := directory.Persons{Store: dir}
	h, err := admin.New(admin.Config{AdminGroup: testrealm.Group, MemberGroup: testrealm.MemberGroup, Burst: 1000,
		Brake: c.svc.brake, Person: c.svc.personHooks().verifier, PersonClient: consoleClient,
		TrustHomes: func(ctx context.Context, who directory.Who) ([]string, error) {
			homes, _, err := TrustHomes(ctx, p, who)
			return homes, err
		}}, c.realm.Verifier(), dir)
	must(t, err)
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	return srv
}

// listedTrustHomes is `trust_homes` of the answer to tok, as sent: absent says the key is not there.
func listedTrustHomes(t *testing.T, srv *httptest.Server, tok string) (homes []string, absent bool) {
	t.Helper()
	req, err := http.NewRequest("GET", srv.URL+"/v1/my-agents", nil)
	must(t, err)
	req.Header.Set("Authorization", "Bearer "+tok)
	res, err := http.DefaultClient.Do(req)
	must(t, err)
	defer res.Body.Close()
	var out map[string]json.RawMessage
	must(t, json.NewDecoder(res.Body).Decode(&out))
	if res.StatusCode != 200 {
		t.Fatalf("GET /v1/my-agents: %d %v", res.StatusCode, out)
	}
	raw, ok := out["trust_homes"]
	if !ok {
		return nil, true
	}
	must(t, json.Unmarshal(raw, &homes))
	if homes == nil {
		t.Fatalf("trust_homes is %s, want a list", raw)
	}
	return homes, false
}

// credentialTrustHomes are the homes of the trust subjects in the credential issued for tok now.
func credentialTrustHomes(t *testing.T, c *cl, tok, anchorToken string) []string {
	t.Helper()
	var homes []string
	for _, s := range trustSubjects(c.personClaimsAt(t, newHost(), tok, time.Now())) {
		parts := strings.Split(s, ".")
		if len(parts) != 3 || parts[2] != anchorToken {
			t.Fatalf("a trust subject that is not trust.<home>.%s: %s", anchorToken, s)
		}
		homes = append(homes, parts[1])
	}
	slices.Sort(homes)
	return homes
}

// wantSameHomes: the answer's list is the credential's, and it holds in and lacks out.
func wantSameHomes(t *testing.T, name string, listed, credential, in, out []string) {
	t.Helper()
	sorted := slices.Clone(listed)
	slices.Sort(sorted)
	if !slices.Equal(sorted, credential) {
		t.Fatalf("%s: trust_homes %v, the credential's trust right names %v", name, sorted, credential)
	}
	for _, h := range in {
		want(t, slices.Contains(listed, h), "%s: %s is missing in %v", name, h, listed)
	}
	for _, h := range out {
		want(t, !slices.Contains(listed, h), "%s: %s is in %v", name, h, listed)
	}
}

func TestMyAgentsNamesTheHomesTheCredentialsTrustRightNames(t *testing.T) {
	c, dir := widerTrustLab(t)
	a := allowedGroups(t, "/teams/alpha\n")
	dir.UseHomeGroups(a, nil)
	c.svc.SetHomeGroups(a)
	offer := &directory.Offer{To: "sub-ann", By: "sub-x", At: time.Now()}
	for _, ch := range []directory.Channel{
		{Name: "grouphome", Owner: "sub-x", Members: []string{"sub-x"}},                     // hers by the token's group only
		{Name: "offeredmember", Owner: "sub-x", Members: []string{"sub-ann"}, Offer: offer}, // in handover to her, a member
		{Name: "offeredonly", Owner: "sub-x", Offer: offer},                                 // in handover to her, no member yet
	} {
		_, err := dir.PutChannel(ctx5(t), ch, 0)
		must(t, err)
	}
	_, err := dir.PutHomeGroups(ctx5(t), directory.HomeGroups{Name: "grouphome", Groups: []directory.HomeGroup{
		{Path: "/teams/alpha", Owner: "sub-x", By: "sub-x", At: time.Now().UTC()}}}, 0)
	must(t, err)
	srv := adminOver(t, c, dir, "ann")
	closed := []string{"halted", "haltedagent", "retiredhome", "retiredowned", "bobhome", "offeredonly"}
	open := []string{"annhome", "xhome", "annowned", "memberhome", "pubmember", "offeredmember"}

	with := c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = []string{operators, testrealm.MemberGroup, "/teams/alpha"} })
	cred := credentialTrustHomes(t, c, with, "ann~k")
	listed, absent := listedTrustHomes(t, srv, with)
	want(t, !absent, "the answer carries no trust_homes")
	wantSameHomes(t, "with the group's claim", listed, cred, append(slices.Clone(open), "grouphome"), closed)
	again, _ := listedTrustHomes(t, srv, with)
	want(t, slices.Equal(listed, again), "a second read gives another list: %v, then %v", listed, again)

	without := c.consoleToken("ann", nil)
	cred = credentialTrustHomes(t, c, without, "ann~k")
	listed, _ = listedTrustHomes(t, srv, without)
	wantSameHomes(t, "without the group's claim", listed, cred, open, append(slices.Clone(closed), "grouphome"))

	// a send-only login (a member who is no operator) has the same homes in its credential
	member := c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = []string{testrealm.MemberGroup, "/teams/alpha"} })
	cred = credentialTrustHomes(t, c, member, "ann~k")
	listed, _ = listedTrustHomes(t, srv, member)
	wantSameHomes(t, "a member's send-only login", listed, cred, append(slices.Clone(open), "grouphome"), closed)
}

// The bound: the homes of the person's agents are never cut, also when they alone are more than
// directory.TrustHomesMax, and the homes without an agent beyond it are in neither.
func TestMyAgentsTrustHomesAreCutAsTheCredentialsAre(t *testing.T) {
	c, dir := trustLab(t)
	_, err := dir.Login(ctx5(t), "sub-long", "long", "long")
	must(t, err)
	exp := time.Now().Add(Lifetime).Unix()
	var agentHomes, spare []string
	for i := range directory.TrustHomesMax + 2 {
		home := fmt.Sprintf("h%02d", i)
		agentHomes = append(agentHomes, home)
		must(t, dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: fmt.Sprintf("agent-long%02d", i), Owner: "long",
			Channels: []string{home}, Home: home, Exp: exp}))
	}
	for i := range 3 {
		home := fmt.Sprintf("a%02d", i)
		spare = append(spare, home)
		_, err := dir.PutChannel(ctx5(t), directory.Channel{Name: home, Owner: "sub-long"}, 0)
		must(t, err)
	}
	srv := adminOver(t, c, dir, "long")
	tok := c.consoleToken("long", nil)
	cred := credentialTrustHomes(t, c, tok, "long")
	listed, _ := listedTrustHomes(t, srv, tok)
	wantSameHomes(t, "above the bound", listed, cred, agentHomes, spare)
	want(t, len(listed) == directory.TrustHomesMax+2, "%d homes, want every agent's home and no other", len(listed))
}

// Below the bound the homes without an agent fill it up, after the agents' homes, alike in both.
func TestMyAgentsTrustHomesFillTheBoundAsTheCredentialsDo(t *testing.T) {
	c, dir := trustLab(t)
	_, err := dir.Login(ctx5(t), "sub-long", "long", "long")
	must(t, err)
	must(t, dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-long1", Owner: "long",
		Channels: []string{"zhome"}, Home: "zhome", Exp: time.Now().Add(Lifetime).Unix()}))
	for i := range directory.TrustHomesMax + 2 {
		_, err := dir.PutChannel(ctx5(t), directory.Channel{Name: fmt.Sprintf("a%02d", i), Owner: "sub-long"}, 0)
		must(t, err)
	}
	srv := adminOver(t, c, dir, "long")
	tok := c.consoleToken("long", nil)
	cred := credentialTrustHomes(t, c, tok, "long")
	listed, _ := listedTrustHomes(t, srv, tok)
	last := fmt.Sprintf("a%02d", directory.TrustHomesMax+1)
	wantSameHomes(t, "at the bound", listed, cred, []string{"zhome", "a00"}, []string{last})
	want(t, len(listed) == directory.TrustHomesMax && listed[0] == "zhome", "%d homes, first %q", len(listed), listed[0])
}

package callout

// The right to publish trust objects (ADR-024, RT-6.52): a person's console login publishes
// <trust>.<home>.<own anchor> in the homes of its own agents and, from 0.134.0 (the amendment of
// 2026-12-31 to ADR-024), in the open homes the person owns or belongs to with no agent there;
// only from a fresh login, nowhere else: not in a halted or retired home, not in another person's
// home, and never on <trust>.in.<home>.* (an invited person's subject to 0.122.0, in no
// credential since 0.123.0);
// no agent, no administrator's login and not the bridge publishes there. Through the real server.

import (
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	natsjwt "github.com/nats-io/jwt/v2"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// trustLab is answerLab with: ann (anchor ann.k) owning an agent in annhome; ann a member of
// memberhome, of halted (a halted home) and of the public channel pubmember (and not of "open"); bob (bob.k) owning
// an agent in bobhome and a member of nothing of ann's.
func trustLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := answerLab(t)
	exp := time.Now().Add(Lifetime).Unix()
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-ann1", Owner: "ann.k",
		Channels: []string{"annhome"}, Home: "annhome", Exp: exp}); err != nil {
		t.Fatal(err)
	}
	for _, ch := range []directory.Channel{
		{Name: "memberhome", Owner: "sub-x", Members: []string{"sub-ann"}},
		{Name: "halted", Owner: "sub-x", Members: []string{"sub-ann"}, Halt: &directory.Halt{By: "sub-x", At: time.Now()}},
		{Name: "pubmember", Owner: "sub-x", Public: true, Members: []string{"sub-ann"}},
		{Name: "bobhome", Owner: "sub-bob", Members: []string{"sub-bob"}},
	} {
		if _, err := dir.PutChannel(ctx5(t), ch, 0); err != nil {
			t.Fatal(err)
		}
	}
	return c, dir
}

// publishedTrust says whether a publish on subject was taken by the server and stored in TRUST.
func (c *cl) publishedTrust(t *testing.T, a *agent, subject string) bool {
	t.Helper()
	before := c.last("TRUST")
	if err := a.nc.Publish(subject, []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	if a.denied(t) {
		return false
	}
	m, err := c.js.GetLastMsg("TRUST", subject)
	if err != nil || m.Sequence <= before {
		t.Fatalf("%s: not denied, but not in TRUST either (%v)", subject, err)
	}
	return true
}

// widerTrustLab is trustLab with: an agent of ann's in xhome, which is sub-x's and names her
// nowhere, and one in haltedagent, her own halted home; annowned, her own home with no agent;
// retiredhome, a retired home she is a member of, and retiredowned, her own retired home.
func widerTrustLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := trustLab(t)
	exp := time.Now().Add(Lifetime).Unix()
	for agent, home := range map[string]string{"agent-ann2": "xhome", "agent-ann3": "haltedagent"} {
		if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: agent, Owner: "ann.k",
			Channels: []string{home}, Home: home, Exp: exp}); err != nil {
			t.Fatal(err)
		}
	}
	for _, ch := range []directory.Channel{
		{Name: "xhome", Owner: "sub-x", Members: []string{"sub-x"}},
		{Name: "annowned", Owner: "sub-ann"},
		{Name: "haltedagent", Owner: "sub-ann", Halt: &directory.Halt{By: "sub-ann", At: time.Now()}},
		{Name: "retiredhome", Owner: "sub-x", Members: []string{"sub-ann"}, Retired: &directory.Retired{By: "sub-x", At: time.Now()}},
		{Name: "retiredowned", Owner: "sub-ann", Retired: &directory.Retired{By: "sub-ann", At: time.Now()}},
	} {
		if _, err := dir.PutChannel(ctx5(t), ch, 0); err != nil {
			t.Fatal(err)
		}
	}
	return c, dir
}

// trustSubjects are the trust subjects of a credential, sorted.
func trustSubjects(uc *natsjwt.UserClaims) []string {
	var out []string
	for _, s := range uc.Permissions.Pub.Allow {
		if strings.HasPrefix(s, "trust.") {
			out = append(out, s)
		}
	}
	slices.Sort(out)
	return out
}

// RT-6.52 step 10a. Until 0.133.x this test was "…OnlyInTheHomesOfTheirOwnAgents" and expected a
// refusal for trust.memberhome.ann~k; that line changed on purpose (issue 1902): a home the person
// owns or is a member of gives the right with no agent of theirs there.
func TestAPersonPublishesTrustObjectsInTheHomesOfTheirAgentsAndTheOpenHomesTheyOwnOrBelongTo(t *testing.T) {
	c, _ := widerTrustLab(t)
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	allowed := []string{
		"trust.annhome.ann~k",    // her agent's home, as before
		"trust.xhome.ann~k",      // her agent in another owner's home that names her nowhere, as before
		"trust.annowned.ann~k",   // her own home, no agent of hers there
		"trust.memberhome.ann~k", // a member, no agent of hers there
		"trust.pubmember.ann~k",  // a member of a public home, which is a membership like any other
	}
	for _, s := range allowed {
		if !c.publishedTrust(t, a, s) {
			t.Fatalf("publish %s was refused", s)
		}
	}
	for _, s := range []string{
		"trust.in.memberhome.ann~k", // a member's subject: gone with the invitation of other persons
		"trust.annhome.bob~k",       // another's anchor
		"trust.in.memberhome.bob~k", // another's anchor
		"trust.bobhome.ann~k",       // a home that is another owner's, where an agent only trusts her
		"trust.in.bobhome.ann~k",    // not a member there
		"trust.memberhome.bob~k",    // her member home, another's anchor
		"trust.haltedagent.ann~k",   // her own halted home, with an agent of hers
		"trust.retiredhome.ann~k",   // a retired home she is a member of
		"trust.retiredowned.ann~k",  // her own retired home
		"trust.open.ann~k",          // a public channel nobody named her a member of
		"trust.cathome.ann~k",       // another person's agent's home
		"trust.in.annhome.ann~k",    // an owner is no member there by that: no member subject
		"trust.halted.ann~k",        // a halted home she is a member of
		"trust.in.halted.ann~k",     // a halted home
		"trust.in.open.ann~k",       // a public channel nobody named her a member of
		"trust.in.pubmember.ann~k",  // a public channel is no membership, even with her in Members
		"trust.lobby.ann~k",         // no record names it
		"trust.annhome.ann~k.x",     // a token more
		"trust.annhome.ann",         // a prefix of the own anchor
		"trust.in.in.memberhome.ann~k",
		"trust.>", "trust.annhome.*", // no wildcard publishes
	} {
		if c.publishedTrust(t, a, s) {
			t.Errorf("publish %s allowed", s)
		}
	}
	uc := c.personClaims(t, key)
	slices.Sort(allowed)
	if got := trustSubjects(uc); !slices.Equal(got, allowed) {
		t.Errorf("the credential's trust subjects %v, want %v", got, allowed)
	}
	for _, s := range uc.Permissions.Pub.Allow {
		if strings.Contains(s, ".in.") {
			t.Errorf("a member's trust subject %q", s)
		}
		if strings.Contains(s, "*") || strings.Contains(s, ">") {
			t.Errorf("a wildcard right %q", s)
		}
	}
	if len(uc.Permissions.Pub.Deny) != 0 || uc.Limits.Payload != MaxPersonPayload {
		t.Fatalf("deny %v, payload %d", uc.Permissions.Pub.Deny, uc.Limits.Payload)
	}
}

// A foreign person: bob, who neither owns nor belongs to any home of ann's, publishes in none of
// them, with or without an agent of ann's there, and never under her anchor; his credential holds
// his own home alone.
func TestAForeignPersonHasNoTrustRightInAnotherOwnersHome(t *testing.T) {
	c, dir := widerTrustLab(t)
	if _, err := dir.Login(ctx5(t), "sub-bob", "bob.k", "bob.k"); err != nil {
		t.Fatal(err)
	}
	tok := c.consoleToken("bob", nil)
	key := newHost()
	a, err := c.operator(tok, key)
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"trust.annhome.bob~k", "trust.in.annhome.bob~k", "trust.in.memberhome.bob~k", "trust.annhome.ann~k",
		"trust.in.memberhome.ann~k", "trust.memberhome.bob~k", "trust.annowned.bob~k", "trust.annowned.ann~k",
		"trust.xhome.bob~k", "trust.pubmember.bob~k", "trust.open.bob~k", "trust.memberhome.ann~k"} {
		if c.publishedTrust(t, a, s) {
			t.Errorf("bob published %s", s)
		}
	}
	// bob's own home is his: he owns it, and his agent runs there
	if got := trustSubjects(c.personClaimsAt(t, key, tok, time.Now())); !slices.Equal(got, []string{"trust.bobhome.bob~k"}) {
		t.Errorf("bob's credential holds %v", got)
	}
}

// The right comes from a fresh login only and ends with its window, as the answer right does.
func TestTheTrustRightComesOnlyFromAFreshLogin(t *testing.T) {
	c, _ := trustLab(t)
	window := int64(AnswerLoginWindow.Seconds())
	for _, x := range []struct {
		name   string
		ago    time.Duration
		noAuth bool
		right  bool
	}{
		{name: "fresh", ago: 5 * time.Minute, right: true},
		{name: "eleven minutes old", ago: 11 * time.Minute},
		{name: "no auth_time", noAuth: true},
		{name: "beyond the skew", ago: -2 * time.Minute},
	} {
		t.Run(x.name, func(t *testing.T) {
			at := time.Now().Add(-x.ago).Unix()
			tok := c.consoleToken("ann", func(m jwt.MapClaims) {
				m["auth_time"] = at
				if x.noAuth {
					delete(m, "auth_time")
				}
			})
			key := newHost()
			a, err := c.operator(tok, key)
			if err != nil {
				t.Fatal(err)
			}
			// her agent's home and a home she is only a member of: both from a fresh login alone
			for _, s := range []string{"trust.annhome.ann~k", "trust.memberhome.ann~k"} {
				if got := c.publishedTrust(t, a, s); got != x.right {
					t.Fatalf("published %s: %v, want %v", s, got, x.right)
				}
			}
			uc := c.personClaimsAt(t, key, tok, time.Now())
			has := slices.ContainsFunc(uc.Permissions.Pub.Allow, func(s string) bool { return strings.HasPrefix(s, "trust.") })
			if has != x.right || x.right && uc.Expires != at+window {
				t.Fatalf("trust right %v, exp %d (login %d)", has, uc.Expires, at)
			}
			// #1167: the answer right holds either way and ends with the credential, also
			// when the window cuts it (both rights in one credential)
			rec := c.ownRecord(t, key)
			if !slices.ContainsFunc(uc.Permissions.Pub.Allow, func(s string) bool { return strings.HasPrefix(s, "bus.ans.") }) ||
				rec.AnswerUntil != rec.Exp {
				t.Fatalf("answer right: record %+v, publish %v", rec, uc.Permissions.Pub.Allow)
			}
		})
	}
}

// The brake holds a console login before any right is made (RT-6.43 step 1).
func TestTheBrakeTakesTheTrustRight(t *testing.T) {
	c, _ := trustLab(t)
	setBrake(t, c.brake, "sub:sub-ann\n")
	if _, err := c.operator(c.consoleToken("ann", nil), newHost()); err == nil {
		t.Fatal("a held login got a credential")
	}
}

// A trust stream that is not there grants nothing: no right to a subject nobody stores.
func TestNoTrustRightWhileTheStreamIsOff(t *testing.T) {
	c, _ := trustLab(t)
	// a consumer management that says the stream is off
	c.svc.SetConsumers(noTrustConsumers{c.mgr})
	key := newHost()
	if _, err := c.operator(c.consoleToken("ann", nil), key); err != nil {
		t.Fatal(err)
	}
	for _, s := range c.personClaims(t, key).Permissions.Pub.Allow {
		if strings.HasPrefix(s, "trust.") {
			t.Errorf("a right to %s while TRUST is off", s)
		}
	}
}

type noTrustConsumers struct{ *consumers.Manager }

func (noTrustConsumers) TrustOn() bool { return false }

// No agent publishes on the trust subjects (no right names them), neither the owner's agent nor a
// guest, and the bridge's pinned rights hold no trust subject at all.
func TestNoAgentAndNotTheBridgePublishesTrustObjects(t *testing.T) {
	c, _ := trustLab(t)
	c.setup()
	c.svc.SetTrust(trustMap{"ann": "ann.k"})
	a, err := c.login("bob", newHost(), Hello{Home: "home", Guests: []string{"secret"}, Trusted: []string{"ann"}})
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"trust.home.bob~k", "trust.in.home.bob~k", "trust.home.ann~k", "trust.annhome.ann~k", "trust.in.memberhome.ann~k"} {
		if c.publishedTrust(t, a, s) {
			t.Errorf("an agent published %s", s)
		}
	}
	raw, err := os.ReadFile("testdata/bridge_rights.json")
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(raw), "trust") || strings.Contains(string(raw), "TRUST") {
		t.Fatal("the bridge's pinned rights name the trust carrier")
	}
}

// RT-6.52 step 10a, the review of #956: a login that made or checked no trust consumer for the
// agent's current home (here none, since the hello names no home) issues a credential that may not
// read deliver.<agent>.trust, as for the goals; with a home the agent reads it.
func TestAnAgentReadsItsTrustSubjectOnlyWhenThisLoginMadeTheConsumer(t *testing.T) {
	c, _ := trustLab(t)
	c.setup()
	host := newHost()
	with, err := c.login("bob", host, Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	subject := consumers.DeliverPrefix + "." + with.name + ".trust"
	if _, err := c.js.ConsumerInfo(consumers.TrustStream, with.name+"_trust"); err != nil {
		t.Fatalf("no trust consumer for the home: %v", err)
	}
	if _, err := with.nc.SubscribeSync(subject); err != nil || with.denied(t) {
		t.Fatalf("the agent with a home may not read its trust subject: %v", err)
	}
	with.nc.Close()
	without, err := c.login("bob", host, Hello{Guests: []string{"secret"}})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := without.nc.SubscribeSync(subject); err != nil {
		t.Fatal(err)
	}
	if !without.denied(t) {
		t.Errorf("the subscription on %s was allowed without a trust consumer made by this login", subject)
	}
}

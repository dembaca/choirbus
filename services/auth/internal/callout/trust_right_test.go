package callout

// The right to publish trust objects (ADR-024, RT-6.52): a person's console login publishes
// <trust>.<home>.<own anchor> in the homes of its own agents and <trust>.in.<home>.<own anchor>
// in the homes its directory record names it a member of, only from a fresh login, nowhere else;
// no agent, no administrator's login and not the bridge publishes there. Through the real server.

import (
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// trustLab is answerLab with: ann (anchor ann.k) owning an agent in annhome; ann a member of
// memberhome, of halted (a halted home) and of the public channel open; bob (bob.k) owning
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

func TestAPersonPublishesTrustObjectsOnlyInTheirOwnHomesAndMemberHomes(t *testing.T) {
	c, _ := trustLab(t)
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"trust.annhome.ann~k", "trust.in.memberhome.ann~k"} {
		if !c.publishedTrust(t, a, s) {
			t.Fatalf("publish %s was refused", s)
		}
	}
	for _, s := range []string{
		"trust.annhome.bob~k",       // another's anchor
		"trust.in.memberhome.bob~k", // another's anchor
		"trust.bobhome.ann~k",       // a home that is another owner's: no owner right
		"trust.in.bobhome.ann~k",    // not a member there
		"trust.memberhome.ann~k",    // a member has no owner's subject
		"trust.in.annhome.ann~k",    // an owner is no member there by that: no member subject
		"trust.halted.ann~k",        // a halted home
		"trust.in.halted.ann~k",     // a halted home
		"trust.in.open.ann~k",       // a public channel is no membership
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
	for _, want := range []string{"trust.annhome.ann~k", "trust.in.memberhome.ann~k"} {
		if !slices.Contains(uc.Permissions.Pub.Allow, want) {
			t.Errorf("credential lacks %s: %v", want, uc.Permissions.Pub.Allow)
		}
	}
	for _, s := range uc.Permissions.Pub.Allow {
		if strings.Contains(s, "*") || strings.Contains(s, ">") {
			t.Errorf("a wildcard right %q", s)
		}
	}
	if len(uc.Permissions.Pub.Deny) != 0 || uc.Limits.Payload != MaxPersonPayload {
		t.Fatalf("deny %v, payload %d", uc.Permissions.Pub.Deny, uc.Limits.Payload)
	}
}

// A foreign person: bob publishes in neither of ann's homes and a person with no home at all
// has no trust right.
func TestAForeignPersonHasNoTrustRightInAnotherOwnersHome(t *testing.T) {
	c, dir := trustLab(t)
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
		"trust.in.memberhome.ann~k", "trust.memberhome.bob~k"} {
		if c.publishedTrust(t, a, s) {
			t.Errorf("bob published %s", s)
		}
	}
	for _, s := range c.personClaimsAt(t, key, tok, time.Now()).Permissions.Pub.Allow {
		if strings.HasPrefix(s, "trust.") && !strings.Contains(s, "bobhome") { // bob's own home is his
			t.Errorf("bob's credential holds %s", s)
		}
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
			if got := c.publishedTrust(t, a, "trust.annhome.ann~k"); got != x.right {
				t.Fatalf("published %v, want %v", got, x.right)
			}
			uc := c.personClaimsAt(t, key, tok, time.Now())
			has := slices.ContainsFunc(uc.Permissions.Pub.Allow, func(s string) bool { return strings.HasPrefix(s, "trust.") })
			if has != x.right || x.right && uc.Expires != at+window {
				t.Fatalf("trust right %v, exp %d (login %d)", has, uc.Expires, at)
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

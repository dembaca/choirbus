package callout

// Only a home's owner changes the home's organisation pattern (ADR-020, ADR-026 point 3, RT-6.62
// step 3, #807): the record travels on <trust>.<home>.<anchor>, and a host takes it only on its
// signer's own subject. Here who may publish on the owner's: the owner's console login and nobody
// else. A chat account holds no NATS credential at all; its words come over the bridge. What a host
// makes of a record someone publishes on their own subject: mcp/tests/test_pattern_rights.py.

import (
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// ownersPattern is the subject the pattern of ann's home counts on.
const ownersPattern = "trust.annhome.ann~k"

func TestOnlyTheOwnersConsoleLoginPublishesTheHomesPattern(t *testing.T) {
	c, dir := trustLab(t)
	// annhome is ann's; bob (an agent of his there) and carl are members
	if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "annhome", Owner: "sub-ann",
		Members: []string{"sub-ann", "sub-bob", "sub-carl"}}, 0); err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{"bob", "carl", "dora", "root"} {
		if _, err := dir.Login(ctx5(t), "sub-"+p, p+".k", p+".k"); err != nil {
			t.Fatal(err)
		}
	}
	exp := time.Now().Add(Lifetime).Unix()
	for _, a := range []directory.AgentTrust{
		{Agent: "agent-bob2", Owner: "bob.k", Channels: []string{"annhome"}, Home: "annhome", Exp: exp},
		{Agent: "agent-dora1", Owner: "dora.k", Channels: []string{"dorahome"}, Home: "dorahome", Exp: exp},
	} {
		if err := dir.PutAgentTrust(ctx5(t), a); err != nil {
			t.Fatal(err)
		}
	}
	console := func(who string, edit func(jwt.MapClaims)) *agent {
		t.Helper()
		a, err := c.operator(c.consoleToken(who, edit), newHost())
		if err != nil {
			t.Fatal(err)
		}
		return a
	}
	refused := func(t *testing.T, a *agent) {
		t.Helper()
		if c.publishedTrust(t, a, ownersPattern) {
			t.Errorf("published %s", ownersPattern)
		}
	}

	// a member with an agent in the home and the owner of another home hold a trust right of their own
	hasOwn := func(t *testing.T, who, subject string) {
		t.Helper()
		a := console(who, nil)
		if !c.publishedTrust(t, a, subject) {
			t.Fatalf("%s was refused %s", who, subject)
		}
		refused(t, a)
	}

	t.Run("a member with an agent in the home", func(t *testing.T) { hasOwn(t, "bob", "trust.annhome.bob~k") })
	t.Run("a member without one", func(t *testing.T) { refused(t, console("carl", nil)) })
	t.Run("the owner of another home", func(t *testing.T) { hasOwn(t, "dora", "trust.dorahome.dora~k") })
	t.Run("an administrator", func(t *testing.T) {
		// The part that grants NATS rights knows no admin group (it counts in the admin API
		// only): this shows the group does nothing here, and its name is arbitrary.
		refused(t, console("root", func(m jwt.MapClaims) {
			m["groups"] = append(m["groups"].([]string), "/bus-admins", "bus-admins")
		}))
	})
	t.Run("an agent's host of another owner", func(t *testing.T) {
		c.setup()
		c.chat.Channels["bob"] = append(c.chat.Channels["bob"], "annhome")
		c.svc.SetTrust(trustMap{"ann": "ann.k"})
		a, err := c.login("bob", newHost(), Hello{Home: "annhome"})
		if err != nil {
			t.Fatal(err)
		}
		refused(t, a)
	})
	t.Run("the bridge", func(t *testing.T) {
		key := newHost()
		pub, err := key.PublicKey()
		if err != nil {
			t.Fatal(err)
		}
		c.svc.cfg.Bridge = Bridge{Nkey: pub}
		a, err := connectBridge(c.lab, key, key)
		if err != nil {
			t.Fatal(err)
		}
		refused(t, a)
	})
	// the counter-check
	t.Run("the owner", func(t *testing.T) {
		if !c.publishedTrust(t, console("ann", nil), ownersPattern) {
			t.Fatalf("the owner was refused %s", ownersPattern)
		}
	})
}

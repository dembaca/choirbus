package callout

import (
	"slices"
	"testing"
	"time"

	"github.com/nats-io/jwt/v2"
	"github.com/nats-io/nats-server/v2/server"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// statusRights are the rights of p that reach a status record's subject
// (<presence>.service.<service>.v1, four tokens), to publish and to subscribe, wildcards
// included. The presence of an agent whose owner is named "service" has three tokens and is none.
func statusRights(p jwt.Permissions) (pub, sub []string) {
	for _, r := range p.Pub.Allow {
		if server.SubjectsCollide(r, "presence.service.*.*") {
			pub = append(pub, r)
		}
	}
	for _, r := range p.Sub.Allow {
		if server.SubjectsCollide(r, "presence.service.*.*") {
			sub = append(sub, r)
		}
	}
	return pub, sub
}

// RT-6.66: no credential the callout issues may write or subscribe to a status record, except
// the bridge's own, which may publish its own record and nothing of the login service's. So
// no agent can fake a healthy service, whatever it, its owner, its home or a channel is named;
// neither can an operator, a member's reader or a send-only login.
func TestOnlyTheBridgeMayWriteAStatusRecordAndOnlyItsOwn(t *testing.T) {
	s := Subjects{Prefix: "bus", Presence: "presence", Stats: "stats", Req: "req", Goals: "goals", AskCards: "askcards"}
	names := []string{"service", "auth", "bridge", "v1", "agent-a"}
	for _, agent := range names {
		for _, owner := range names {
			for _, home := range names {
				p := s.permissions(agent, owner, home, []string{home, "service", "auth", "bridge", "v1"})
				if pub, sub := statusRights(p); len(pub)+len(sub) != 0 {
					t.Fatalf("agent %s of %s in %s: publish %v, subscribe %v", agent, owner, home, pub, sub)
				}
			}
		}
	}
	login := "service"
	// role wishes (RT-6.70) for agents named like the services, in a home named "service"
	statusWish := wishRight{prefix: "presence", targets: []directory.WishTarget{{Home: "service", Agent: "auth"}, {Home: "service", Agent: "bridge"}}}
	for what, p := range map[string]jwt.Permissions{
		"an operator": personPermissions("bus", "service", login, personRights{homes: []string{"service", "auth", "v1"},
			trust: trustRight{prefix: "trust", owned: []string{"service", "auth"}}, wish: statusWish, req: "req"}),
		"a member's reader": memberPermissions("bus", "service", login, memberAnswer{homes: []string{"service", "auth", "v1"}}, statusWish, "req"),
		"a send-only login": senderPermissions(trustRight{prefix: "trust", owned: []string{"service", "auth"}}, "service"),
	} {
		if pub, sub := statusRights(p); len(pub)+len(sub) != 0 {
			t.Errorf("%s: publish %v, subscribe %v", what, pub, sub)
		}
	}
	for _, carried := range [][]string{nil, {"service", "auth", "v1", "dev"}} {
		pub, sub := statusRights(s.bridgePermissions(carried))
		if !slices.Equal(pub, []string{"presence.service.bridge.v1"}) || len(sub) != 0 {
			t.Errorf("the bridge carrying %v: publish %v, subscribe %v", carried, pub, sub)
		}
	}
	if consumers.ServiceStatusSubject("presence", "auth") != "presence.service.auth.v1" ||
		consumers.ServiceStatusSubject("presence", bridgeName) != "presence.service.bridge.v1" {
		t.Fatal("the subjects changed")
	}
}

// RT-6.66, against a NATS server: an operator's presence consumer is made with the new filter
// (NATS refuses a consumer whose filters overlap) and delivers both services' records; no other
// consumer on PRESENCE has a filter that matches them, an agent's among them; and NATS refuses
// an agent's publish on either subject and its subscription to them.
func TestTheStatusRecordsReachOperatorsOnly(t *testing.T) {
	c, fp := personLab(t)
	fp.visible = []string{"home", "lobby"}
	c.setup()
	bob, err := c.login("bob", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatalf("an agent: %v", err)
	}
	key := newHost()
	ann, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatalf("an operator: %v", err)
	}
	login := loginToken(key)
	subjects := []string{"presence.service.auth.v1", "presence.service.bridge.v1"}
	own, _ := consumers.PersonConsumerNames("person-ann~k", login)
	ci := c.info("PRESENCE", own)
	if ci == nil || !slices.Contains(ci.Config.FilterSubjects, "presence.service.*.v1") {
		t.Fatalf("the operator's presence consumer: %+v", ci)
	}
	for i, a := range ci.Config.FilterSubjects {
		for _, b := range ci.Config.FilterSubjects[i+1:] {
			if server.SubjectsCollide(a, b) {
				t.Errorf("the filters %s and %s overlap", a, b)
			}
		}
	}
	n := 0
	for other := range c.js.ConsumersInfo("PRESENCE") {
		n++
		if other.Name == own {
			continue
		}
		filters := slices.DeleteFunc(append(slices.Clone(other.Config.FilterSubjects), other.Config.FilterSubject),
			func(f string) bool { return f == "" })
		if len(filters) == 0 {
			t.Errorf("the consumer %s has no filter: it reads all of PRESENCE", other.Name)
		}
		for _, f := range filters {
			if server.SubjectsCollide(f, "presence.service.*.*") {
				t.Errorf("the consumer %s reads the status records by %q", other.Name, f)
			}
		}
	}
	if n < 2 {
		t.Fatalf("only %d consumers looked at", n)
	}
	got := c.listen(ann, "deliver.person."+login+".presence")
	for _, s := range subjects {
		c.publishIn("PRESENCE", s, `{"v":1}`)
	}
	seen := map[string]bool{}
	deadline := time.After(3 * time.Second)
	for len(seen) < len(subjects) {
		select {
		case m := <-got:
			if slices.Contains(subjects, m.Subject) {
				seen[m.Subject] = true
			}
		case <-deadline:
			t.Fatalf("the operator got only %v", seen)
		}
	}
	for _, s := range subjects {
		if err := bob.nc.Publish(s, []byte(`{"v":1,"state":"ok"}`)); err != nil {
			t.Fatal(err)
		}
		if !bob.denied(t) {
			t.Errorf("an agent published %s", s)
		}
	}
	for _, s := range []string{"presence.service.>", "presence.service.auth.v1", "presence.service.*.v1"} {
		if _, err := bob.nc.SubscribeSync(s); err != nil {
			t.Fatal(err)
		}
		if !bob.denied(t) {
			t.Errorf("an agent subscribed to %s", s)
		}
	}
	// what the agent tried never reached the stream: the last record is the one written above
	if m, err := c.js.GetLastMsg("PRESENCE", "presence.service.auth.v1"); err != nil || string(m.Data) != `{"v":1}` {
		t.Fatalf("the record in PRESENCE: %v, %v", m, err)
	}
}

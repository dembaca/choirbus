package callout

// A new agent shows for a logged-in member at once, not at the console's next renewal (#1329,
// ADR-035 point 3, RT-6.43 step 4), through the real server, JetStream and directory.

import (
	"context"
	"errors"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// deliveries are what a member's presence consumer delivered to their listener on the deliver
// subject, as the console has one: the bodies of the records.
type deliveries struct {
	mu     sync.Mutex
	bodies []string
}

// has says whether a record whose body holds all of the words came.
func (l *deliveries) has(words ...string) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	for _, b := range l.bodies {
		if !slices.ContainsFunc(words, func(w string) bool { return !strings.Contains(b, w) }) {
			return true
		}
	}
	return false
}

// memberReading connects ann as a member reader, quick passes (the waits are the tests'), and
// listens on her presence deliver subject when listen is set.
func memberReading(t *testing.T, listen bool) (*cl, *deliveries, string) {
	t.Helper()
	c, dir := memberLab(t)
	c.svc.SetAttester(natsAttester{c.nc})
	c.svc.SetTrustIndex(&directory.TrustIndex{Store: dir, Log: slogTo(c.logs)})
	c.chat.Channels["ann"] = []string{"annown"}
	c.chat.Channels["bob"] = []string{"home"}
	t.Cleanup(func() {
		if t.Failed() {
			t.Log(c.logs.String())
		}
	})
	c.svc.members.wait, c.svc.members.gap = 400*time.Millisecond, 200*time.Millisecond
	key := newHost()
	a, err := c.reader(c.memberTok(nil), MemberReadKind, key)
	if err != nil {
		t.Fatalf("a member naming the read kind was refused: %v", err)
	}
	l := &deliveries{}
	login := loginToken(key)
	if listen {
		if _, err := a.nc.Subscribe("deliver.person."+login+".presence", func(m *nats.Msg) {
			l.mu.Lock()
			defer l.mu.Unlock()
			l.bodies = append(l.bodies, string(m.Data))
		}); err != nil {
			t.Fatal(err)
		}
		_ = a.nc.Flush()
	}
	return c, l, login
}

// hasAttestation: a record of the agent that is not the presence the test wrote.
func (l *deliveries) hasAttestation(name string) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	for _, b := range l.bodies {
		if strings.Contains(b, name) && !strings.Contains(b, "presence of ") {
			return true
		}
	}
	return false
}

// natsAttester writes the records to the bus as the service's own publisher does.
type natsAttester struct{ nc *nats.Conn }

func (a natsAttester) Publish(_ context.Context, subject string, body []byte) error {
	if err := a.nc.Publish(subject, body); err != nil {
		return err
	}
	return a.nc.Flush()
}

func containsAll(have, want []string) bool {
	return !slices.ContainsFunc(want, func(w string) bool { return !slices.Contains(have, w) })
}

func presenceFilters(c *cl, login string) []string {
	pres, _ := consumers.PersonConsumerNames("person-ann~k", login)
	if ci := c.info("PRESENCE", pres); ci != nil {
		return ci.Config.FilterSubjects
	}
	return nil
}

func TestAMembersOwnNewAgentAndItsRecordsReachThemWithoutARenewal(t *testing.T) {
	c, l, login := memberReading(t, true)
	a, err := c.login("ann", newHost(), Hello{Home: "annown"})
	if err != nil {
		t.Fatal(err)
	}
	// the attestation is written with the credential, the presence by the agent right after: both
	// before the member's consumer is made anew
	if err := c.nc.Publish("presence.ann."+a.name, []byte(`{"v":1,"is":"presence of `+a.name+`"}`)); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the new agent's filters", func() bool {
		return slices.Contains(presenceFilters(c, login), "presence.ann."+a.name)
	})
	waitFor(t, "the presence delivered", func() bool { return l.has("presence of " + a.name) })
	waitFor(t, "the attestation delivered", func() bool { return l.has(a.name) && l.hasAttestation(a.name) })
	if !strings.Contains(c.logs.String(), "person consumer made anew") {
		t.Errorf("no new consumer in the log: %s", c.logs.String())
	}
}

func TestAnAgentOfAnotherPersonInNoHomeOfTheirsDoesNotAppear(t *testing.T) {
	c, _, login := memberReading(t, true)
	before := presenceFilters(c, login)
	b, err := c.login("bob", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(1500 * time.Millisecond) // a pass has run by now
	if now := presenceFilters(c, login); !slices.Equal(now, before) || slices.Contains(now, "presence.bob."+b.name) {
		t.Fatalf("filters changed: %v -> %v", before, now)
	}
}

func TestARenewalOfAKnownAgentMakesNothingAnew(t *testing.T) {
	c, _, login := memberReading(t, true)
	host := newHost()
	a, err := c.login("ann", host, Hello{Home: "annown"})
	if err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the new agent's filters", func() bool {
		return slices.Contains(presenceFilters(c, login), "presence.ann."+a.name)
	})
	time.Sleep(time.Second)
	n := strings.Count(c.logs.String(), "person consumer made anew")
	if _, err := c.login("ann", host, Hello{Home: "annown"}); err != nil {
		t.Fatal(err)
	}
	time.Sleep(1500 * time.Millisecond)
	if got := strings.Count(c.logs.String(), "person consumer made anew"); got != n {
		t.Fatalf("a renewal made %d consumer(s) anew", got-n)
	}
}

func TestManyLoginsAtOnceMakeAFewConsumersAnew(t *testing.T) {
	c, _, login := memberReading(t, true)
	var names []string
	for range 5 {
		a, err := c.login("ann", newHost(), Hello{Home: "annown"})
		if err != nil {
			t.Fatal(err)
		}
		names = append(names, "presence.ann."+a.name)
	}
	waitFor(t, "all five agents' filters", func() bool { return containsAll(presenceFilters(c, login), names) })
	if got := strings.Count(c.logs.String(), "person consumer made anew"); got > 2 {
		t.Fatalf("five logins made %d consumers anew", got)
	}
}

func TestAMemberWhoNobodyListensForIsLeftAlone(t *testing.T) {
	c, _, login := memberReading(t, false)
	before := presenceFilters(c, login)
	if _, err := c.login("ann", newHost(), Hello{Home: "annown"}); err != nil {
		t.Fatal(err)
	}
	time.Sleep(1500 * time.Millisecond)
	if now := presenceFilters(c, login); !slices.Equal(now, before) {
		t.Fatalf("a consumer nobody listens on was made anew: %v", now)
	}
}

// brokenSphere is the directory whose sphere cannot be read.
type brokenSphere struct{ Persons }

func (brokenSphere) Sphere(context.Context, string) (directory.Sphere, error) {
	return directory.Sphere{}, errors.New("directory down")
}

func TestAnUnreadableSphereChangesNothing(t *testing.T) {
	c, _, login := memberReading(t, true)
	before := presenceFilters(c, login)
	h := c.svc.personHooks()
	c.svc.SetPersons(h.verifier, brokenSphere{h.dir})
	if _, err := c.login("ann", newHost(), Hello{Home: "annown"}); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the warning", func() bool { return strings.Contains(c.logs.String(), "directory down") })
	if now := presenceFilters(c, login); !slices.Equal(now, before) {
		t.Fatalf("filters changed with an unreadable sphere: %v", now)
	}
}

func TestAnOperatorsConsumerIsNeverAdjusted(t *testing.T) {
	c, _, _ := memberReading(t, false)
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	login := loginToken(key)
	if _, err := a.nc.Subscribe("deliver.person."+login+".presence", func(*nats.Msg) {}); err != nil {
		t.Fatal(err)
	}
	_ = a.nc.Flush()
	pres, _ := consumers.PersonConsumerNames("person-ann~k", login)
	before := c.info("PRESENCE", pres)
	if before == nil {
		t.Fatal("no operator consumer")
	}
	if _, err := c.login("ann", newHost(), Hello{Home: "annown"}); err != nil {
		t.Fatal(err)
	}
	time.Sleep(1500 * time.Millisecond) // a pass has run by now
	now := c.info("PRESENCE", pres)
	if now == nil {
		t.Fatal("the operator's consumer is gone")
	}
	if !slices.Equal(now.Config.FilterSubjects, before.Config.FilterSubjects) {
		t.Fatalf("an operator's filters were changed: %v", now.Config.FilterSubjects)
	}
	if !now.Created.Equal(before.Created) {
		t.Fatal("an operator's consumer was made anew")
	}
}

// countedLogins counts how often a pass looks for the logged-in members.
type countedLogins struct {
	*consumers.Manager
	passes atomic.Int32
}

func (c *countedLogins) MemberLogins(ctx context.Context) ([]consumers.MemberLogin, error) {
	c.passes.Add(1)
	return c.Manager.MemberLogins(ctx)
}

func TestAnAgentThatComesBackAfterItsRecordRanOutIsNewAgain(t *testing.T) {
	c, _, _ := memberReading(t, true)
	cl := &countedLogins{Manager: c.mgr}
	c.svc.SetConsumers(cl)
	ran := time.Now().Add(2500 * time.Millisecond)
	rec := directory.AgentTrust{Agent: "agent-back", Owner: "ann", Home: "annown", Channels: []string{"annown"}, Exp: ran.Unix()}
	c.svc.agentIndexed(rec)
	waitFor(t, "the first pass", func() bool { return cl.passes.Load() == 1 })
	c.svc.agentIndexed(rec) // a renewal with the same record, its record still valid
	time.Sleep(900 * time.Millisecond)
	if n := cl.passes.Load(); n != 1 {
		t.Fatalf("a renewal of a known agent made %d passes", n)
	}
	// the record ran out: the same agent with the same homes is new again
	time.Sleep(time.Until(ran) + 1100*time.Millisecond)
	rec.Exp = time.Now().Add(time.Hour).Unix()
	c.svc.agentIndexed(rec)
	waitFor(t, "the second pass", func() bool { return cl.passes.Load() == 2 })
}

// hangingSphere is a directory whose sphere read waits for its deadline.
type hangingSphere struct{ Persons }

func (hangingSphere) Sphere(ctx context.Context, _ string) (directory.Sphere, error) {
	<-ctx.Done()
	return directory.Sphere{}, ctx.Err()
}

func TestAHangingDirectoryHoldsOneMembersLockOnlyForTheirOwnDeadline(t *testing.T) {
	old := memberRefreshEach
	memberRefreshEach = 150 * time.Millisecond
	t.Cleanup(func() { memberRefreshEach = old })
	c, _, _ := memberReading(t, true)
	h := c.svc.personHooks()
	c.svc.SetPersons(h.verifier, hangingSphere{h.dir})
	start := time.Now()
	if _, err := c.login("ann", newHost(), Hello{Home: "annown"}); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the member's deadline", func() bool { return strings.Contains(c.logs.String(), "context deadline exceeded") })
	if d := time.Since(start); d > 2*time.Second {
		t.Fatalf("the member waited %v, the pass's whole deadline", d)
	}
}

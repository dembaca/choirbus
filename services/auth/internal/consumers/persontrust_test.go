package consumers

import (
	"context"
	"errors"
	"log/slog"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// The trust consumer of a console login (#1595, RT-6.52 step 10a): the person's own signed
// settings, in every home, and nobody else's.

func trustLogin(t *testing.T) (*Manager, context.Context) {
	t.Helper()
	m, err := New(embedded(t), Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Second)
	t.Cleanup(cancel)
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
	return m, ctx
}

var annID, bobID = Identity{Anchor: "ann.k", Sub: "sub-ann"}, Identity{Anchor: "bob.k", Sub: "sub-bob"}

func ensureTrustOf(t *testing.T, m *Manager, ctx context.Context, l consoleLogin, id Identity) {
	t.Helper()
	if ok, err := m.EnsurePersonTrust(ctx, l.person, id, l.token); err != nil || !ok {
		t.Fatalf("the trust consumer of %s: %v %v", l.person, ok, err)
	}
}

// untilHeartbeat reads what the login's trust consumer delivers up to its next idle heartbeat:
// the records' subjects and the number the heartbeat names (Nats-Last-Consumer).
func untilHeartbeat(t *testing.T, sub *nats.Subscription) (subjects []string, last string) {
	t.Helper()
	for {
		msg, err := sub.NextMsg(3 * PersonTrustHeartbeat)
		if err != nil {
			t.Fatalf("no idle heartbeat: %v (after %v)", err, subjects)
		}
		if msg.Header.Get("Status") == "100" {
			return subjects, msg.Header.Get("Nats-Last-Consumer")
		}
		subjects = append(subjects, msg.Subject)
	}
}

func subscribeTrust(t *testing.T, nc *nats.Conn, l consoleLogin) *nats.Subscription {
	t.Helper()
	sub, err := nc.SubscribeSync(PersonDeliver(l.token, "trust"))
	if err != nil {
		t.Fatal(err)
	}
	return sub
}

func TestATrustFilterIsTheLoginsOwnAnchorInEveryHome(t *testing.T) {
	for anchor, want := range map[string]string{"alice": "trust.*.alice", "carol.k": "trust.*.carol~k",
		"-": "", "": "", "Bad Name": "", "a>b": "", "*": "", ">": ""} {
		if got := PersonTrustFilter("trust", anchor); got != want {
			t.Errorf("anchor %q: filter %q, want %q", anchor, got, want)
		}
	}
}

// The heartbeat's number is what the consumer delivered: the person's own records of every home,
// never another person's, and 0 where none matched.
func TestAHeartbeatNamesHowManyOfThePersonsOwnRecordsCame(t *testing.T) {
	t.Parallel()
	m, ctx := trustLogin(t)
	publishEach(t, m.nc, TrustStream, [][2]string{{"trust.home.ann~k", "1"}, {"trust.home.bob~k", "x"}, {"trust.other.ann~k", "2"},
		{"trust.home.ann~k", "3"}, {"trust.home.ann", "x"}, {"trust.in.home.ann~k", "x"}})
	carol := consoleLogin{"person-carol", "u" + strings.Repeat("d", 55)}
	annSub, carolSub := subscribeTrust(t, m.nc, ann1), subscribeTrust(t, m.nc, carol)
	ensureTrustOf(t, m, ctx, ann1, annID)
	ensureTrustOf(t, m, ctx, carol, Identity{Anchor: "carol", Sub: "sub-carol"})
	got, last := untilHeartbeat(t, annSub)
	if want := []string{"trust.home.ann~k", "trust.other.ann~k", "trust.home.ann~k"}; !slices.Equal(got, want) || last != "3" {
		t.Errorf("delivered %v, heartbeat %q, want %v and 3", got, last, want)
	}
	if got, last := untilHeartbeat(t, carolSub); len(got) != 0 || last != "0" {
		t.Errorf("a person who sent nothing: delivered %v, heartbeat %q, want none and 0", got, last)
	}
}

// A renewal keeps the consumer: a new connection of the same login gets the heartbeats with the
// number so far and no record again.
func TestARenewalKeepsTheTrustConsumerAndItsNumber(t *testing.T) {
	t.Parallel()
	m, ctx := trustLogin(t)
	publishEach(t, m.nc, TrustStream, [][2]string{{"trust.home.ann~k", "1"}, {"trust.other.ann~k", "2"}})
	first := subscribeTrust(t, m.nc, ann1)
	ensureTrustOf(t, m, ctx, ann1, annID)
	if got, last := untilHeartbeat(t, first); len(got) != 2 || last != "2" {
		t.Fatalf("delivered %v, heartbeat %q", got, last)
	}
	own := loginConsumer{TrustStream, PersonTrustName(ann1.person, ann1.token), ann1.person}
	made := madeAt(t, m, own)
	if err := first.Unsubscribe(); err != nil {
		t.Fatal(err)
	}
	ensureTrustOf(t, m, ctx, ann1, annID)
	if again := madeAt(t, m, own); !again.Equal(made) {
		t.Fatalf("made anew at the renewal: %v, before %v", again, made)
	}
	if got, last := untilHeartbeat(t, subscribeTrust(t, m.nc, ann1)); len(got) != 0 || last != "2" {
		t.Fatalf("after the renewal: delivered %v, heartbeat %q, want none and 2", got, last)
	}
}

// Its settings, and what makes it anew: one without the heartbeat or with another one, or with a
// wider filter, is not the one wanted.
func TestATrustConsumerWithOtherSettingsIsMadeAnew(t *testing.T) {
	t.Parallel()
	m, ctx := trustLogin(t)
	name := PersonTrustName(ann1.person, ann1.token)
	for what, change := range map[string]func(*nats.ConsumerConfig){
		"no heartbeat":      func(c *nats.ConsumerConfig) { c.Heartbeat = 0 },
		"another heartbeat": func(c *nats.ConsumerConfig) { c.Heartbeat = 2 * PersonTrustHeartbeat },
		"every person's":    func(c *nats.ConsumerConfig) { c.FilterSubjects = []string{"trust.*.*"} },
	} {
		ensureTrustOf(t, m, ctx, ann1, annID)
		ci, err := m.js.ConsumerInfo(TrustStream, name)
		if err != nil {
			t.Fatal(err)
		}
		c := ci.Config
		if c.Heartbeat != PersonTrustHeartbeat || !slices.Equal(filtersOf(c), []string{"trust.*.ann~k"}) ||
			c.DeliverPolicy != nats.DeliverAllPolicy || c.AckPolicy != nats.AckNonePolicy || !c.MemoryStorage || c.FlowControl ||
			c.InactiveThreshold != PersonInactiveThreshold || c.DeliverSubject != PersonDeliver(ann1.token, "trust") ||
			c.Metadata[metaPerson] != ann1.person || c.Metadata[metaAnchor] != "ann.k" || c.Metadata[metaSub] != "sub-ann" {
			t.Fatalf("the consumer's settings: %+v", c)
		}
		c.FilterSubject = ""
		change(&c)
		if err := m.js.DeleteConsumer(TrustStream, name); err != nil {
			t.Fatal(err)
		}
		if _, err := m.js.AddConsumer(TrustStream, &c); err != nil {
			t.Fatalf("%s: %v", what, err)
		}
		ensureTrustOf(t, m, ctx, ann1, annID)
		if ci, err = m.js.ConsumerInfo(TrustStream, name); err != nil || ci.Config.Heartbeat != PersonTrustHeartbeat ||
			!slices.Equal(filtersOf(ci.Config), []string{"trust.*.ann~k"}) {
			t.Errorf("%s was kept: %+v, %v", what, ci, err)
		}
	}
}

// The heartbeat is the trust consumer's alone: any other consumer of a person's, of an agent's or
// of the metrics page that has one is not the one wanted.
func TestNoOtherConsumerMayHaveAHeartbeat(t *testing.T) {
	with := nats.ConsumerConfig{AckPolicy: nats.AckNonePolicy, Heartbeat: PersonTrustHeartbeat}
	plain := nats.ConsumerConfig{AckPolicy: nats.AckNonePolicy}
	if samePerson(with, plain) || same(with, plain) || sameMetricsConsumer(with, plain) {
		t.Error("a consumer with a heartbeat is taken for one without")
	}
	if same(with, with) || sameMetricsConsumer(with, with) {
		t.Error("an agent's or the metrics page's consumer may have a heartbeat")
	}
	if samePerson(plain, with) || !samePerson(with, with) {
		t.Error("the trust consumer's heartbeat is not checked")
	}
}

// A consumer of its name that is someone else's refuses the login; without an anchor there is none,
// and one of this person's own from before goes; without the stream the login goes on without it.
func TestATrustConsumerThatIsSomeoneElsesOrCannotBeMade(t *testing.T) {
	t.Parallel()
	m, ctx := trustLogin(t)
	name := PersonTrustName(ann1.person, ann1.token)
	if _, err := m.js.AddConsumer(TrustStream, &nats.ConsumerConfig{Durable: name, DeliverSubject: "deliver.elsewhere",
		AckPolicy: nats.AckNonePolicy, Metadata: map[string]string{metaPerson: "person-bob"}}); err != nil {
		t.Fatal(err)
	}
	if ok, err := m.EnsurePersonTrust(ctx, ann1.person, annID, ann1.token); ok || !errors.Is(err, errNotTheirs) {
		t.Fatalf("someone else's consumer: %v %v", ok, err)
	}
	if err := m.js.DeleteConsumer(TrustStream, name); err != nil {
		t.Fatal(err)
	}
	for _, anchor := range []string{"", "-"} {
		ensureTrustOf(t, m, ctx, ann1, annID)
		if ok, err := m.EnsurePersonTrust(ctx, ann1.person, Identity{Anchor: anchor}, ann1.token); ok || err != nil {
			t.Fatalf("anchor %q: %v %v", anchor, ok, err)
		}
		if _, err := m.js.ConsumerInfo(TrustStream, name); !errors.Is(err, nats.ErrConsumerNotFound) {
			t.Fatalf("anchor %q: a consumer stands: %v", anchor, err)
		}
	}
	if err := m.js.DeleteStream(TrustStream); err != nil {
		t.Fatal(err)
	}
	if ok, err := m.EnsurePersonTrust(ctx, ann1.person, annID, ann1.token); ok || err != nil {
		t.Fatalf("without the stream: %v %v", ok, err)
	}
	m.noTrust.Store(true)
	if ok, err := m.EnsurePersonTrust(ctx, ann1.person, annID, ann1.token); ok || err != nil {
		t.Fatalf("with the carrier off: %v %v", ok, err)
	}
}

type brakeOn string

func (b brakeOn) Holds(sub, _ string) string {
	if sub == string(b) {
		return "sub"
	}
	return ""
}

// The emergency brake's sweep takes a held person's trust consumers of every login and no other's;
// a closed home takes none, since what comes is the person's own.
func TestTheBrakesSweepTakesAPersonsTrustConsumers(t *testing.T) {
	t.Parallel()
	m, ctx := trustLogin(t)
	ensureTrustOf(t, m, ctx, ann1, annID)
	ensureTrustOf(t, m, ctx, ann2, annID)
	ensureTrustOf(t, m, ctx, bob, bobID)
	there := func() (n []string) {
		for name := range m.js.ConsumerNames(TrustStream) {
			n = append(n, name)
		}
		slices.Sort(n)
		return n
	}
	if err := m.SweepChannel(ctx, "home"); err != nil || len(there()) != 3 {
		t.Fatalf("after a home closed: %v, %v", there(), err)
	}
	if err := m.SweepBrake(ctx, brakeOn("sub-ann")); err != nil {
		t.Fatal(err)
	}
	if got := there(); !slices.Equal(got, []string{PersonTrustName(bob.person, bob.token)}) {
		t.Fatalf("after the brake: %v", got)
	}
}

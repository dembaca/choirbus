package consumers

import (
	"context"
	"log/slog"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// RT-6.50 step 8: a halted or retired home's consumers go at once, those of
// the channel alone, and a name that merely starts alike stays.
func TestSweepChannelRemovesOnlyThatChannelsConsumers(t *testing.T) {
	nc := embedded(t)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
	if err := m.EnsureGoals(ctx); err != nil {
		t.Fatal(err)
	}
	if err := m.Reconcile(ctx, "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	if err := m.Reconcile(ctx, "agent-b", "bob", "bob", []string{"devops"}, "devops", nil); err != nil {
		t.Fatal(err)
	}
	// A home whose name ends like dev's consumers: its consumers end in _ch_dev.
	if err := m.Reconcile(ctx, "agent-c", "carol", "carol", []string{"a_ch_dev"}, "a_ch_dev", nil); err != nil {
		t.Fatal(err)
	}
	login := "u" + strings.Repeat("a", 55)
	id := Identity{Anchor: "ann.k", Sub: "sub-ann"}
	if _, err := m.EnsurePersonGoals(ctx, "person-ann", id, login, []string{"dev", "devops"}); err != nil {
		t.Fatal(err)
	}
	if _, err := m.EnsurePersonGoals(ctx, "person-cat", Identity{Anchor: "cat.k", Sub: "sub-cat"}, login, []string{"dev"}); err != nil {
		t.Fatal(err)
	}
	if _, err := m.EnsurePersonGoals(ctx, "person-bob", Identity{Anchor: "bob.k", Sub: "sub-bob"}, login, []string{"devops"}); err != nil {
		t.Fatal(err)
	}
	exists := func(stream, name string) bool {
		_, err := m.js.ConsumerInfo(stream, name)
		return err == nil
	}
	for _, n := range []string{"agent-a_ch_dev", "agent-a_hu_dev", "agent-b_ch_devops", "agent-b_hu_devops"} {
		if !exists(BusStream, n) {
			t.Fatalf("%s not made", n)
		}
	}
	if !exists(TrustStream, "agent-a_trust") || !exists(TrustStream, "agent-b_trust") {
		t.Fatal("trust consumers not made")
	}
	if !exists(GoalsStream, "agent-a_goals") || !exists(GoalsStream, "person-ann_"+login+"_goals") {
		t.Fatal("goal consumers not made")
	}
	if err := m.SweepChannel(ctx, "dev"); err != nil {
		t.Fatalf("SweepChannel: %v", err)
	}
	for _, c := range []struct {
		stream, name string
		want         bool
	}{
		{BusStream, "agent-a_ch_dev", false}, {BusStream, "agent-a_hu_dev", false},
		{GoalsStream, "agent-a_goals", false}, {TrustStream, "agent-a_trust", false},
		{TrustStream, "agent-b_trust", true}, {TrustStream, "agent-c_trust", true},
		{GoalsStream, "person-ann_" + login + "_goals", true},  // names devops too
		{GoalsStream, "person-cat_" + login + "_goals", false}, // names dev alone
		{BusStream, "agent-b_ch_devops", true}, {BusStream, "agent-b_hu_devops", true},
		{GoalsStream, "agent-b_goals", true},
		{BusStream, "agent-c_ch_a_ch_dev", true}, {BusStream, "agent-c_hu_a_ch_dev", true}, // another home
		{GoalsStream, "agent-c_goals", true},
		{GoalsStream, "person-bob_" + login + "_goals", true},
	} {
		if got := exists(c.stream, c.name); got != c.want {
			t.Errorf("%s/%s exists %v, want %v", c.stream, c.name, got, c.want)
		}
	}
	wantHomes(t, m, GoalsStream, "person-ann_"+login+"_goals", "goals.devops.v1", "devops")
	if err := m.SweepChannel(ctx, "Bad.Name"); err == nil {
		t.Error("an invalid channel name was swept")
	}
}

// wantHomes checks a console login's consumer: its filters and the channels in its metadata.
func wantHomes(t *testing.T, m *Manager, stream, name, filters, channels string) {
	t.Helper()
	ci, err := m.js.ConsumerInfo(stream, name)
	if err != nil {
		t.Errorf("%s/%s: %v", stream, name, err)
		return
	}
	if got := strings.Join(filtersOf(ci.Config), " "); got != filters {
		t.Errorf("%s/%s filters %q, want %q", stream, name, got, filters)
	}
	if got := ci.Config.Metadata[metaChannels]; got != channels {
		t.Errorf("%s/%s channels %q, want %q", stream, name, got, channels)
	}
}

// gone says whether the server has no such consumer.
func gone(t *testing.T, m *Manager, stream, name string) bool {
	t.Helper()
	ci, err := m.info(t.Context(), stream, name)
	if err != nil {
		t.Fatal(err)
	}
	return ci == nil
}

// sweepLab is a manager on nc with its streams.
func sweepLab(t *testing.T, nc *nats.Conn) *Manager {
	t.Helper()
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
	return m
}

var (
	loginA = "u" + strings.Repeat("a", 55)
	loginB = "u" + strings.Repeat("b", 55)
)

// ensureRecords makes or keeps the login's goals and askcards consumers, as a credential does.
func ensureRecords(t *testing.T, m *Manager, person, login string, channels ...string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	id := Identity{Anchor: person + ".k", Sub: "sub-" + person}
	if ok, err := m.EnsurePersonGoals(ctx, person, id, login, channels); err != nil || !ok {
		t.Fatalf("the goals consumer of %s: %v %v", person, ok, err)
	}
	if ok, err := m.EnsurePersonAskCards(ctx, person, id, login, channels); err != nil || !ok {
		t.Fatalf("the askcards consumer of %s: %v %v", person, ok, err)
	}
}

// sweepWithin closes the home and fails the test when the sweep takes longer than the most.
func sweepWithin(t *testing.T, m *Manager, home string, most time.Duration) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second) // admin/homes.go, sweepHome
	defer cancel()
	start := time.Now()
	if err := m.SweepChannel(ctx, home); err != nil {
		t.Fatalf("SweepChannel: %v", err)
	}
	if took := time.Since(start); took > most {
		t.Errorf("the sweep took %v, want at most %v", took, most)
	}
}

// waitForWaiter waits until somebody waits for the lock that the test holds.
func waitForWaiter(t *testing.T, m *Manager, key string) {
	t.Helper()
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		m.lmu.Lock()
		e := m.locks[key]
		waits := e != nil && e.refs > 1
		m.lmu.Unlock()
		if waits {
			return
		}
	}
	t.Fatal("nobody waits for the lock")
}

func wantNoLocks(t *testing.T, m *Manager) {
	t.Helper()
	m.lmu.Lock()
	defer m.lmu.Unlock()
	if len(m.locks) != 0 {
		t.Errorf("%d locks left", len(m.locks))
	}
}

// RT-6.50 step 8 (#1803): closing one home cuts no console login off from the others. Its
// goals and askcards consumers go on with the next message of the other home, repeat nothing,
// deliver nothing of the closed one, and the next credential keeps them.
func TestSweepChannelKeepsAConsoleLoginsOtherHomes(t *testing.T) {
	m := sweepLab(t, embedded(t))
	type reader struct {
		person, login string
		sub           map[string]*nats.Subscription // per stream
		made          map[string]time.Time
	}
	streams := []struct{ stream, what, before, after string }{
		{GoalsStream, "goals", "goals.", ".v1"},
		{AskCardsStream, "askcards", "askcards.", ".agent-a.17"},
	}
	publish := func(home, text string) {
		t.Helper()
		for _, s := range streams {
			if err := m.nc.Publish(s.before+home+s.after, []byte(text)); err != nil { // the streams send no ack
				t.Fatal(err)
			}
		}
	}
	readers := []*reader{{person: "person-ann", login: loginA}, {person: "person-ann", login: loginB},
		{person: "person-bob", login: "u" + strings.Repeat("c", 55)}}
	next := func(r *reader, stream, home, text string) {
		t.Helper()
		msg, err := r.sub[stream].NextMsg(5 * time.Second)
		if err != nil {
			t.Fatalf("%s of %s: %v, want %q of %s", stream, r.person, err, text, home)
		}
		if !strings.Contains(msg.Subject, "."+home+".") || string(msg.Data) != text {
			t.Fatalf("%s of %s: got %s %q, want %q of %s", stream, r.person, msg.Subject, msg.Data, text, home)
		}
	}
	for _, r := range readers {
		r.sub, r.made = map[string]*nats.Subscription{}, map[string]time.Time{}
		for _, s := range streams {
			sub, err := m.nc.SubscribeSync(PersonDeliver(r.login, s.what))
			if err != nil {
				t.Fatal(err)
			}
			r.sub[s.stream] = sub
		}
		ensureRecords(t, m, r.person, r.login, "dev", "devops")
		for _, s := range streams {
			ci, err := m.js.ConsumerInfo(s.stream, r.person+"_"+r.login+"_"+s.what)
			if err != nil {
				t.Fatal(err)
			}
			r.made[s.stream] = ci.Created
		}
	}
	publish("dev", "one")
	publish("devops", "two")
	for _, r := range readers {
		for _, s := range streams {
			next(r, s.stream, "dev", "one")
			next(r, s.stream, "devops", "two")
		}
	}

	sweepWithin(t, m, "dev", 5*time.Second)
	publish("dev", "closed")
	publish("devops", "three")
	for _, r := range readers { // the first one after the sweep, before any new credential
		for _, s := range streams {
			next(r, s.stream, "devops", "three")
		}
	}
	for _, r := range readers {
		ensureRecords(t, m, r.person, r.login, "devops") // the next credential
	}
	publish("devops", "four")
	for _, r := range readers {
		for _, s := range streams {
			next(r, s.stream, "devops", "four")
			name := r.person + "_" + r.login + "_" + s.what
			wantHomes(t, m, s.stream, name, s.before+"devops"+strings.Replace(s.after, ".agent-a.17", ".*.*", 1), "devops")
			if ci, err := m.js.ConsumerInfo(s.stream, name); err != nil || !ci.Created.Equal(r.made[s.stream]) {
				t.Errorf("%s was made anew: %v", name, err)
			}
		}
	}
	wantNoLocks(t, m)
}

// A console login's consumer that cannot be updated is deleted: the closed home's records do
// not go on. Here the service's user may not write consumers on GOALS, so no answer comes.
func TestSweepChannelDeletesAConsumerItCannotUpdate(t *testing.T) {
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true,
		Users: []*server.User{{Username: "all", Password: "pwd"}, {Username: "noupdate", Password: "pwd",
			Permissions: &server.Permissions{Publish: &server.SubjectPermission{Deny: []string{"$JS.API.CONSUMER.CREATE.GOALS.>"}}}}}})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	connect := func(user string) *nats.Conn {
		nc, err := nats.Connect(srv.ClientURL(), nats.UserInfo(user, "pwd"), nats.ErrorHandler(func(*nats.Conn, *nats.Subscription, error) {}))
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(nc.Close)
		return nc
	}
	ensureRecords(t, sweepLab(t, connect("all")), "person-ann", loginA, "dev", "devops")
	m := sweepLab(t, connect("noupdate"))
	sweepWithin(t, m, "dev", trimTimeout+3*time.Second)
	if !gone(t, m, GoalsStream, PersonGoalsName("person-ann", loginA)) {
		t.Error("the goals consumer still delivers the closed home")
	}
	wantHomes(t, m, AskCardsStream, PersonAskCardsName("person-ann", loginA), "askcards.devops.*.*", "devops")
	wantNoLocks(t, m)
}

// Logins of a person that stay busy hold the sweep up for trimTimeout a stream at most: their
// consumers are deleted, another person's is trimmed all the same, and no lock is left.
func TestSweepChannelDeletesTheConsumersOfABusyPerson(t *testing.T) {
	m := sweepLab(t, embedded(t))
	ensureRecords(t, m, "person-ann", loginA, "dev", "devops")
	ensureRecords(t, m, "person-ann", loginB, "dev", "devops")
	ensureRecords(t, m, "person-bob", loginA, "dev", "devops")
	unlock := m.lock("person\x00person-ann")
	sweepWithin(t, m, "dev", 2*trimTimeout+3*time.Second) // GOALS and ASKCARDS
	for _, login := range []string{loginA, loginB} {
		if !gone(t, m, GoalsStream, PersonGoalsName("person-ann", login)) || !gone(t, m, AskCardsStream, PersonAskCardsName("person-ann", login)) {
			t.Errorf("a consumer of the busy login %s still delivers the closed home", login)
		}
	}
	wantHomes(t, m, GoalsStream, PersonGoalsName("person-bob", loginA), "goals.devops.v1", "devops")
	wantHomes(t, m, AskCardsStream, PersonAskCardsName("person-bob", loginA), "askcards.devops.*.*", "devops")
	unlock()
	wantNoLocks(t, m)
}

// sweepBehindALogin starts the sweep of dev while the test holds the person's lock, as a login
// does, runs step once the sweep waits for that lock, and returns when the sweep is over.
func sweepBehindALogin(t *testing.T, m *Manager, person string, step func()) {
	t.Helper()
	key := "person\x00" + person
	unlock := m.lock(key)
	done := make(chan error, 1)
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	go func() { done <- m.SweepChannel(ctx, "dev") }()
	waitForWaiter(t, m, key)
	step()
	unlock()
	if err := <-done; err != nil {
		t.Fatalf("SweepChannel: %v", err)
	}
	wantNoLocks(t, m)
}

// The sweep waits for a login that is under way and then trims.
func TestSweepChannelWaitsForALoginUnderWay(t *testing.T) {
	m := sweepLab(t, embedded(t))
	ensureRecords(t, m, "person-ann", loginA, "dev", "devops")
	name := PersonGoalsName("person-ann", loginA)
	sweepBehindALogin(t, m, "person-ann", func() {
		wantHomes(t, m, GoalsStream, name, "goals.dev.v1 goals.devops.v1", "dev,devops") // not before the login is through
	})
	wantHomes(t, m, GoalsStream, name, "goals.devops.v1", "devops")
}

// A consumer that a login made anew after the sweep had listed it is judged by what it is now:
// without the closed home it is left as it is, with the closed home alone it goes.
func TestSweepChannelReadsAConsumerAgainUnderTheLock(t *testing.T) {
	for _, c := range []struct {
		now  string // the one home it names now
		gone bool
	}{{"ops", false}, {"dev", true}} {
		t.Run(c.now, func(t *testing.T) {
			m := sweepLab(t, embedded(t))
			ensureRecords(t, m, "person-ann", loginA, "dev", "devops")
			name := PersonGoalsName("person-ann", loginA)
			var made time.Time
			sweepBehindALogin(t, m, "person-ann", func() {
				ci, err := m.js.ConsumerInfo(GoalsStream, name)
				if err != nil {
					t.Fatal(err)
				}
				cfg := ci.Config
				cfg.FilterSubject, cfg.FilterSubjects = "", []string{"goals." + c.now + ".v1"}
				cfg.Metadata[metaChannels] = c.now
				if err := m.delete(t.Context(), GoalsStream, name); err != nil {
					t.Fatal(err)
				}
				if ci, err = m.js.AddConsumer(GoalsStream, &cfg); err != nil {
					t.Fatal(err)
				}
				made = ci.Created
			})
			if c.gone {
				if !gone(t, m, GoalsStream, name) {
					t.Error("the consumer still delivers the closed home")
				}
				return
			}
			wantHomes(t, m, GoalsStream, name, "goals."+c.now+".v1", c.now)
			if ci, err := m.js.ConsumerInfo(GoalsStream, name); err != nil || !ci.Created.Equal(made) {
				t.Errorf("the login's new consumer was touched: %v", err)
			}
		})
	}
}

// An agent's consumer is never trimmed, also not one an older release gave a second filter.
func TestSweepChannelDeletesAnAgentsConsumerWithAnotherFilter(t *testing.T) {
	m := sweepLab(t, embedded(t))
	if _, err := m.js.AddConsumer(TrustStream, &nats.ConsumerConfig{
		Durable: "agent-a_trust", DeliverSubject: "deliver.agent-a.trust", AckPolicy: nats.AckNonePolicy,
		FilterSubjects: []string{"trust.dev.*", "trust.in.dev.*"}, Metadata: map[string]string{metaAgent: "agent-a", metaOwner: "alice"},
	}); err != nil {
		t.Fatal(err)
	}
	sweepWithin(t, m, "dev", 5*time.Second)
	if !gone(t, m, TrustStream, "agent-a_trust") {
		t.Error("the agent's consumer stayed")
	}
}

// updateOnly makes no consumer that is gone (the client's UpdateConsumer would), and that is
// no error.
func TestUpdateOnlyMakesNoConsumer(t *testing.T) {
	m := sweepLab(t, embedded(t))
	cfg := nats.ConsumerConfig{Durable: "person-ann_goals", DeliverSubject: "deliver.person.x.goals",
		AckPolicy: nats.AckNonePolicy, FilterSubjects: []string{"goals.devops.v1"}}
	if err := m.updateOnly(t.Context(), GoalsStream, cfg.Durable, cfg); err != nil {
		t.Errorf("updateOnly: %v", err)
	}
	if !gone(t, m, GoalsStream, cfg.Durable) {
		t.Error("the update made the consumer")
	}
}

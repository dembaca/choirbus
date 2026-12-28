package consumers

import (
	"context"
	"log/slog"
	"slices"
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
		{GoalsStream, "person-ann_" + login + "_goals", true}, // names devops too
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
	wantHomes(t, m, loginConsumer{stream: GoalsStream, name: "person-ann_" + login + "_goals"}, "devops")
	if err := m.SweepChannel(ctx, "Bad.Name"); err == nil {
		t.Error("an invalid channel name was swept")
	}
}

// consoleLogin is one login of a person at the console.
type consoleLogin struct{ person, token string }

var (
	ann1 = consoleLogin{"person-ann", "u" + strings.Repeat("a", 55)}
	ann2 = consoleLogin{"person-ann", "u" + strings.Repeat("b", 55)}
	bob  = consoleLogin{"person-bob", "u" + strings.Repeat("c", 55)}
)

func (l consoleLogin) goals() loginConsumer {
	return loginConsumer{GoalsStream, PersonGoalsName(l.person, l.token), l.person}
}

func (l consoleLogin) cards() loginConsumer {
	return loginConsumer{AskCardsStream, PersonAskCardsName(l.person, l.token), l.person}
}

func (l consoleLogin) lock() string { return "person\x00" + l.person }

// wantHomes checks that a console login's consumer names exactly the homes (sorted), in its
// filters and in its metadata.
func wantHomes(t *testing.T, m *Manager, c loginConsumer, homes ...string) {
	t.Helper()
	ci, err := m.js.ConsumerInfo(c.stream, c.name)
	if err != nil {
		t.Errorf("%s/%s: %v", c.stream, c.name, err)
		return
	}
	var filters []string
	for _, h := range homes {
		filters = append(filters, map[string]string{GoalsStream: "goals." + h + ".v1", AskCardsStream: "askcards." + h + ".*.*"}[c.stream])
	}
	if got := filtersOf(ci.Config); !slices.Equal(got, filters) {
		t.Errorf("%s/%s filters %q, want %q", c.stream, c.name, got, filters)
	}
	if got, want := ci.Config.Metadata[metaChannels], strings.Join(homes, ","); got != want {
		t.Errorf("%s/%s channels %q, want %q", c.stream, c.name, got, want)
	}
}

// madeAt is when the consumer was made.
func madeAt(t *testing.T, m *Manager, c loginConsumer) time.Time {
	t.Helper()
	ci, err := m.js.ConsumerInfo(c.stream, c.name)
	if err != nil {
		t.Fatalf("%s/%s: %v", c.stream, c.name, err)
	}
	return ci.Created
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

// wantBothGone checks that the login has neither its goals nor its askcards consumer.
func wantBothGone(t *testing.T, m *Manager, l consoleLogin) {
	t.Helper()
	for _, c := range []loginConsumer{l.goals(), l.cards()} {
		if !gone(t, m, c.stream, c.name) {
			t.Errorf("%s/%s still delivers the closed home", c.stream, c.name)
		}
	}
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

// ensureRecords makes or keeps the login's goals and askcards consumers, as a credential does.
func ensureRecords(t *testing.T, m *Manager, l consoleLogin, homes ...string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	id := Identity{Anchor: l.person + ".k", Sub: "sub-" + l.person}
	if ok, err := m.EnsurePersonGoals(ctx, l.person, id, l.token, homes); err != nil || !ok {
		t.Fatalf("the goals consumer of %s: %v %v", l.person, ok, err)
	}
	if ok, err := m.EnsurePersonAskCards(ctx, l.person, id, l.token, homes); err != nil || !ok {
		t.Fatalf("the askcards consumer of %s: %v %v", l.person, ok, err)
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

// lockRefs is how many hold the lock or wait for it.
func lockRefs(m *Manager, key string) int {
	m.lmu.Lock()
	defer m.lmu.Unlock()
	if e := m.locks[key]; e != nil {
		return e.refs
	}
	return 0
}

// until waits for ok until end.
func until(t *testing.T, end time.Time, what string, ok func() bool) {
	t.Helper()
	for !ok() {
		if time.Now().After(end) {
			t.Fatalf("not in time: %s", what)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func wantNoLocks(t *testing.T, m *Manager) {
	t.Helper()
	m.lmu.Lock()
	defer m.lmu.Unlock()
	if len(m.locks) != 0 {
		t.Errorf("%d locks left", len(m.locks))
	}
}

// reader is a console login that listens to its goals and its ask cards.
type reader struct {
	consoleLogin
	subs map[loginConsumer]*nats.Subscription
	made map[loginConsumer]time.Time
}

// read makes the login's consumers for the homes, with the subscriptions in place before.
func read(t *testing.T, m *Manager, l consoleLogin, homes ...string) *reader {
	t.Helper()
	r := &reader{l, map[loginConsumer]*nats.Subscription{}, map[loginConsumer]time.Time{}}
	for c, what := range map[loginConsumer]string{l.goals(): "goals", l.cards(): "askcards"} {
		sub, err := m.nc.SubscribeSync(PersonDeliver(l.token, what))
		if err != nil {
			t.Fatal(err)
		}
		r.subs[c] = sub
	}
	ensureRecords(t, m, l, homes...)
	for c := range r.subs {
		r.made[c] = madeAt(t, m, c)
	}
	return r
}

// next checks that the next goal record and the next ask card are those with the home and text.
func (r *reader) next(t *testing.T, home, text string) {
	t.Helper()
	for c, sub := range r.subs {
		msg, err := sub.NextMsg(5 * time.Second)
		if err != nil {
			t.Fatalf("%s: %v, want %q of %s", c.name, err, text, home)
		}
		if !strings.Contains(msg.Subject, "."+home+".") || string(msg.Data) != text {
			t.Fatalf("%s: got %s %q, want %q of %s", c.name, msg.Subject, msg.Data, text, home)
		}
	}
}

// wantKept checks that both consumers are the ones made at first and name the homes.
func (r *reader) wantKept(t *testing.T, m *Manager, homes ...string) {
	t.Helper()
	for c, made := range r.made {
		wantHomes(t, m, c, homes...)
		if !madeAt(t, m, c).Equal(made) {
			t.Errorf("%s was made anew", c.name)
		}
	}
}

// publishRecords publishes a goal record and an ask card of the home.
func publishRecords(t *testing.T, m *Manager, home, text string) {
	t.Helper()
	for _, subject := range []string{"goals." + home + ".v1", "askcards." + home + ".agent-a.17"} {
		if err := m.nc.Publish(subject, []byte(text)); err != nil { // the streams send no ack
			t.Fatal(err)
		}
	}
}

// RT-6.50 step 8 (#1803): closing one home cuts no console login off from the others. Its
// goals and askcards consumers go on with the next message of the other home, repeat nothing,
// deliver nothing of the closed one, and the next credential keeps them.
func TestSweepChannelKeepsAConsoleLoginsOtherHomes(t *testing.T) {
	m := sweepLab(t, embedded(t))
	var readers []*reader
	for _, l := range []consoleLogin{ann1, ann2, bob} {
		readers = append(readers, read(t, m, l, "dev", "devops"))
	}
	publishRecords(t, m, "dev", "one")
	publishRecords(t, m, "devops", "two")
	for _, r := range readers {
		r.next(t, "dev", "one")
		r.next(t, "devops", "two")
	}

	sweepWithin(t, m, "dev", 5*time.Second)
	publishRecords(t, m, "dev", "closed")
	publishRecords(t, m, "devops", "three")
	for _, r := range readers { // the first one after the sweep, before any new credential
		r.next(t, "devops", "three")
	}
	for _, r := range readers {
		ensureRecords(t, m, r.consoleLogin, "devops") // the next credential
	}
	publishRecords(t, m, "devops", "four")
	for _, r := range readers {
		r.next(t, "devops", "four")
		r.wantKept(t, m, "devops")
	}
	wantNoLocks(t, m)
}

// A console login's consumer that names the closed home alone goes.
func TestSweepChannelDeletesAConsoleLoginsConsumerOfThatHomeAlone(t *testing.T) {
	m := sweepLab(t, embedded(t))
	ensureRecords(t, m, ann1, "dev")
	sweepWithin(t, m, "dev", 5*time.Second)
	wantBothGone(t, m, ann1)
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
	ensureRecords(t, sweepLab(t, connect("all")), ann1, "dev", "devops")
	m := sweepLab(t, connect("noupdate"))
	sweepWithin(t, m, "dev", trimTimeout-time.Millisecond) // half of it under the lock, so the askcards consumer gets its turn
	if !gone(t, m, GoalsStream, ann1.goals().name) {
		t.Error("the goals consumer still delivers the closed home")
	}
	wantHomes(t, m, ann1.cards(), "devops")
	wantNoLocks(t, m)
}

// Logins of a person that stay busy hold the sweep up for one trimTimeout at most, however many
// consumers and streams: theirs are deleted, another person's are trimmed all the same, and no
// lock is left.
func TestSweepChannelDeletesTheConsumersOfABusyPerson(t *testing.T) {
	m := sweepLab(t, embedded(t))
	for _, l := range []consoleLogin{ann1, ann2, bob} {
		ensureRecords(t, m, l, "dev", "devops")
	}
	unlock := m.lock(ann1.lock())
	sweepWithin(t, m, "dev", trimTimeout+1500*time.Millisecond) // less than two of them
	wantBothGone(t, m, ann1)
	wantBothGone(t, m, ann2)
	wantHomes(t, m, bob.goals(), "devops")
	wantHomes(t, m, bob.cards(), "devops")
	unlock()
	wantNoLocks(t, m)
}

// sweepBehindALogin starts the sweep of dev while the test holds the person's lock, as a login
// does, runs step once the sweep waits for that lock, and returns when the sweep is over.
func sweepBehindALogin(t *testing.T, m *Manager, l consoleLogin, step func()) {
	t.Helper()
	unlock := m.lock(l.lock())
	done := make(chan error, 1)
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	go func() { done <- m.SweepChannel(ctx, "dev") }()
	until(t, time.Now().Add(5*time.Second), "the sweep waits for the lock", func() bool { return lockRefs(m, l.lock()) > 1 })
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
	ensureRecords(t, m, ann1, "dev", "devops")
	sweepBehindALogin(t, m, ann1, func() {
		wantHomes(t, m, ann1.goals(), "dev", "devops") // not before the login is through
	})
	wantHomes(t, m, ann1.goals(), "devops")
}

// While a trim on GOALS waits for a login, the sweep goes on: an agent's consumer in a later
// stream is gone before that wait can end.
func TestSweepChannelDeletesInLaterStreamsWhileATrimWaits(t *testing.T) {
	m := sweepLab(t, embedded(t))
	ensureRecords(t, m, ann1, "dev", "devops")
	if err := m.Reconcile(t.Context(), "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	if gone(t, m, TrustStream, "agent-a_trust") {
		t.Fatal("the agent's trust consumer was not made")
	}
	end := time.Now().Add(trimTimeout) // the trims start later, so their wait ends later
	sweepBehindALogin(t, m, ann1, func() {
		until(t, end, "the agent's trust consumer is deleted", func() bool { return gone(t, m, TrustStream, "agent-a_trust") })
		wantHomes(t, m, ann1.goals(), "dev", "devops") // its trim still waits
	})
	wantHomes(t, m, ann1.goals(), "devops")
}

// remake deletes the consumer and makes it anew for the one home, and says when.
func remake(t *testing.T, m *Manager, l consoleLogin, home string) time.Time {
	t.Helper()
	c := l.goals()
	ci, err := m.js.ConsumerInfo(c.stream, c.name)
	if err != nil {
		t.Fatal(err)
	}
	cfg := ci.Config
	cfg.FilterSubject, cfg.FilterSubjects = "", []string{"goals." + home + ".v1"}
	cfg.Metadata[metaChannels] = home
	if err := m.delete(t.Context(), c.stream, c.name); err != nil {
		t.Fatal(err)
	}
	if ci, err = m.js.AddConsumer(c.stream, &cfg); err != nil {
		t.Fatal(err)
	}
	return ci.Created
}

// A consumer that a login made anew after the sweep had listed it is judged by what it is now:
// without the closed home it is left as it is, with the closed home alone it goes.
func TestSweepChannelReadsAConsumerAgainUnderTheLock(t *testing.T) {
	t.Run("without the closed home", func(t *testing.T) {
		m := sweepLab(t, embedded(t))
		ensureRecords(t, m, ann1, "dev", "devops")
		var made time.Time
		sweepBehindALogin(t, m, ann1, func() { made = remake(t, m, ann1, "ops") })
		wantHomes(t, m, ann1.goals(), "ops")
		if !madeAt(t, m, ann1.goals()).Equal(made) {
			t.Error("the login's new consumer was made anew")
		}
	})
	t.Run("the closed home alone", func(t *testing.T) {
		m := sweepLab(t, embedded(t))
		ensureRecords(t, m, ann1, "dev", "devops")
		sweepBehindALogin(t, m, ann1, func() { remake(t, m, ann1, "dev") })
		if !gone(t, m, GoalsStream, ann1.goals().name) {
			t.Error("the consumer still delivers the closed home")
		}
	})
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
	c := ann1.goals()
	cfg := nats.ConsumerConfig{Durable: c.name, DeliverSubject: "deliver.person.x.goals",
		AckPolicy: nats.AckNonePolicy, FilterSubjects: []string{"goals.devops.v1"}}
	if err := m.updateOnly(t.Context(), c, cfg); err != nil {
		t.Errorf("updateOnly: %v", err)
	}
	if !gone(t, m, c.stream, c.name) {
		t.Error("the update made the consumer")
	}
}

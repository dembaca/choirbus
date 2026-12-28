package consumers

import (
	"context"
	"log/slog"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// RT-6.35 step 3a: a pause is lifted explicitly at its end. These tests read that a pause_until is
// gone (or not); a server whose own wake-up comes too early is not needed for it.

// liftPause is the labs' PauseAfterLoss; the people's and the direct messages' consumers 1.5 times it.
const liftPause = 400 * time.Millisecond

type liftLab struct {
	*testing.T
	nc    *nats.Conn
	logs  *lockedBuf
	ahead atomic.Int64 // how far this lab's managers' clock is ahead of the server's
}

func newLiftLab(t *testing.T, nc *nats.Conn) *liftLab {
	return &liftLab{T: t, nc: nc, logs: &lockedBuf{}}
}

// manager is one process of the service, with its streams.
func (l *liftLab) manager(pause time.Duration) *Manager {
	l.Helper()
	m, err := New(l.nc, Config{Bus: "bus", Presence: "presence", PauseAfterLoss: pause, Log: slog.New(slog.NewTextHandler(l.logs, nil)),
		Now: func() time.Time { return time.Now().Add(time.Duration(l.ahead.Load())) }})
	if err != nil {
		l.Fatal(err)
	}
	if err := m.EnsureStreams(l.ctx()); err != nil {
		l.Fatal(err)
	}
	return m
}

func (l *liftLab) ctx() context.Context {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	l.Cleanup(cancel)
	return ctx
}

// login is one credential of agent-a in dev, after a lost connection or not.
func (l *liftLab) login(m *Manager, lost bool) {
	l.Helper()
	if err := m.Reconcile(AfterLoss(l.ctx(), lost), "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		l.Fatal(err)
	}
}

// run has m lift pauses until the test ends or the stop is called, which waits for its end.
func (l *liftLab) run(m *Manager) (stop func()) {
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); m.LiftPauses(ctx) }()
	stop = func() { cancel(); <-done }
	l.Cleanup(stop)
	return stop
}

// agentConsumers are agent-a's, one in every stream of the agents and three in BUS.
var agentConsumers = []named{{BusStream, "agent-a_ch_dev"}, {BusStream, "agent-a_hu_dev"}, {BusStream, "agent-a_dm"},
	{PresenceStream, "agent-a_presence"}, {GoalsStream, "agent-a_goals"}, {TrustStream, "agent-a_trust"}, {KeysStream, "agent-a_keys"}}

type madeConsumer struct {
	Created time.Time `json:"created"`
	Config  struct {
		PauseUntil time.Time `json:"pause_until"` // zero: none
	} `json:"config"`
}

func (l *liftLab) read(c named) (ci madeConsumer) {
	l.Helper()
	m := &Manager{nc: l.nc}
	if err := m.api(l.ctx(), "$JS.API.CONSUMER.INFO."+c.stream+"."+c.name, nil, &ci); err != nil {
		l.Fatalf("%s: %v", c.name, err)
	}
	return ci
}

// until is the consumer's pause_until, zero when it has none.
func (l *liftLab) until(c named) time.Time { l.Helper(); return l.read(c).Config.PauseUntil }

// wantLifted waits for the pause to go and fails when it goes before its end.
func (l *liftLab) wantLifted(c named) {
	l.Helper()
	var last time.Time
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		u := l.until(c)
		if u.IsZero() {
			if time.Now().Before(last) {
				l.Fatalf("%s: lifted %v before its end", c.name, time.Until(last))
			}
			return
		}
		last = u
	}
	l.Fatalf("%s: still has pause_until %v, %v after it", c.name, last, time.Since(last))
}

// look has m look at the pauses that are due until done, 10 s at most: a try that misses its time
// on a slow machine comes again.
func (l *liftLab) look(m *Manager, done func() bool) {
	l.Helper()
	for end := time.Now().Add(10 * time.Second); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		if m.liftDue(l.ctx()); done() {
			return
		}
	}
}

// pauseRequests counts the requests that change a pause.
func (l *liftLab) pauseRequests() *atomic.Int32 {
	l.Helper()
	var n atomic.Int32
	if _, err := l.nc.Subscribe("$JS.API.CONSUMER.PAUSE.>", func(*nats.Msg) { n.Add(1) }); err != nil {
		l.Fatal(err)
	}
	return &n
}

// Every consumer a login after a lost connection makes, in every stream, is made paused and
// lifted after its end; what waited comes once. The lifted ones are the ones wanted: the next
// login keeps each that it keeps anyway.
func TestAPauseIsLiftedAtItsEnd(t *testing.T) {
	l := newLiftLab(t, embedded(t))
	m := l.manager(time.Second) // longer than the login and the reads below take
	sub, err := l.nc.SubscribeSync(DeliverPrefix + ".agent-a.ch.dev")
	if err != nil {
		t.Fatal(err)
	}
	stop := l.run(m)
	time.Sleep(liftEvery) // its look at the start is over: what it lifts, the login told it
	l.login(m, true)
	made := map[named]time.Time{}
	for _, c := range agentConsumers {
		ci := l.read(c)
		if ci.Config.PauseUntil.IsZero() {
			t.Fatalf("%s is not made paused", c.name)
		}
		made[c] = ci.Created
	}
	if err := l.nc.Publish("bus.ch.dev.agent-b", []byte("waited")); err != nil {
		t.Fatal(err)
	}
	for _, c := range agentConsumers {
		l.wantLifted(c)
	}
	if msg, err := sub.NextMsg(2 * time.Second); err != nil || string(msg.Data) != "waited" {
		t.Fatalf("what waited did not come: %v", err)
	}
	if msg, err := sub.NextMsg(300 * time.Millisecond); err == nil {
		t.Fatalf("%q came as well", msg.Data)
	}
	stop()
	if len(m.pauses) != 0 {
		t.Fatalf("still remembered: %v", m.pauses)
	}
	l.login(m, false)
	for _, c := range agentConsumers[:4] { // the goals, trust and keys ones are made anew at every login
		if again := l.read(c).Created; !again.Equal(made[c]) {
			t.Errorf("%s: the next login made a lifted consumer anew", c.name)
		}
	}
}

// A consumer deleted and made anew with a later pause keeps that pause, although this process
// remembers the old one's end: made anew here by another process, which this one knows nothing of.
func TestANewerPauseOfARemadeConsumerStays(t *testing.T) {
	l := newLiftLab(t, embedded(t))
	first, second := l.manager(liftPause), l.manager(time.Hour)
	l.login(first, true)
	l.login(second, true)
	for _, c := range agentConsumers[3:] { // those a login after a loss makes anew
		if time.Until(l.until(c)) < 50*time.Minute {
			t.Fatalf("%s: not made anew with the later pause", c.name)
		}
	}
	time.Sleep(2 * liftPause)   // the first pause is over
	l.look(first, func() bool { // the three lifted, the others noted at their newer end
		for _, p := range first.pauses {
			if time.Until(p.look) < 50*time.Minute {
				return false
			}
		}
		return true
	})
	for _, c := range agentConsumers[3:] {
		if time.Until(l.until(c)) < 50*time.Minute {
			t.Errorf("%s: the newer pause was lifted", c.name)
		}
		if p, ok := first.pauses[c]; !ok || time.Until(p.look) < 50*time.Minute {
			t.Errorf("%s: not looked at again at the newer end: %v", c.name, p)
		}
	}
	for _, c := range agentConsumers[:3] {
		if !l.until(c).IsZero() {
			t.Errorf("%s: its pause, the first one, is over and not lifted", c.name)
		}
	}
}

// The service's clock ahead of the server's: over by its own, a pause still runs by the server's,
// the one that counts.
func TestAPauseThatStillRunsByTheServersClockStays(t *testing.T) {
	l := newLiftLab(t, embedded(t))
	m := l.manager(time.Minute)
	l.login(m, true)
	l.ahead.Store(int64(time.Hour))
	l.look(m, func() bool {
		for _, p := range m.pauses {
			if p.tries > 0 {
				return false
			}
		}
		return true
	})
	for _, c := range agentConsumers {
		if l.until(c).IsZero() {
			t.Errorf("%s: lifted before its end by the server's clock", c.name)
		}
		if left := m.pauses[c].look.Sub(m.cfg.Now()); left < 50*time.Second || left > 90*time.Second {
			t.Errorf("%s: looked at again in %v, want what the server says remains", c.name, left)
		}
	}
}

// What an earlier process paused and did not live to lift is lifted by the next one's start,
// whether the pause was over by then or not.
func TestAPauseOfAnEarlierProcessIsLifted(t *testing.T) {
	for name, wait := range map[string]time.Duration{"over at the start": 2 * liftPause, "still running at the start": 0} {
		t.Run(name, func(t *testing.T) {
			l := newLiftLab(t, embedded(t))
			l.login(l.manager(liftPause), true)
			time.Sleep(wait)
			l.run(l.manager(liftPause))
			for _, c := range agentConsumers {
				l.wantLifted(c)
			}
		})
	}
}

// A refused lift is tried again, the log says so once, a login goes through all the same, and
// once the server takes the request the pause goes.
func TestAFailedLiftIsTriedAgain(t *testing.T) {
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true,
		Users: []*server.User{{Username: "all", Password: "pwd"}, {Username: "nopause", Password: "pwd",
			Permissions: &server.Permissions{Publish: &server.SubjectPermission{Deny: []string{"$JS.API.CONSUMER.PAUSE.>"}}}}}})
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
	l := newLiftLab(t, connect("nopause"))
	m := l.manager(liftPause)
	l.login(m, true)
	time.Sleep(2 * liftPause)
	dm := agentConsumers[2]
	for try := 1; try <= liftTries+1; try++ {
		m.liftDue(l.ctx())
		if p := m.pauses[dm]; p.tries != try {
			t.Fatalf("after try %d: %+v", try, p)
		}
		if want := min(1, try/liftTries); strings.Count(l.logs.String(), "consumer="+dm.name+" ") != want {
			t.Fatalf("after try %d: want %d log lines for %s: %s", try, want, dm.name, l.logs)
		}
		l.ahead.Add(int64(liftRetryMax))
	}
	l.login(m, false)
	m.nc = connect("all")
	l.look(m, func() bool { return len(m.pauses) == 0 })
	for _, c := range agentConsumers[:4] {
		if !l.until(c).IsZero() {
			t.Errorf("%s: not lifted once the request was taken", c.name)
		}
	}
	if len(m.pauses) != 0 {
		t.Errorf("still remembered: %v", m.pauses)
	}
}

// While a stream is off the start asks nothing of it and says nothing; once it is on, what an
// earlier process paused there is lifted.
func TestAStreamThatIsOffIsLookedAtOnceItIsOn(t *testing.T) {
	l := newLiftLab(t, embedded(t))
	l.login(l.manager(liftPause), true)
	var asked atomic.Int32
	if _, err := l.nc.Subscribe("$JS.API.CONSUMER.LIST."+KeysStream, func(*nats.Msg) { asked.Add(1) }); err != nil {
		t.Fatal(err)
	}
	m := l.manager(liftPause)
	m.noKeys.Store(true)
	l.run(m)
	keys := agentConsumers[6]
	for _, c := range agentConsumers[:6] {
		l.wantLifted(c)
	}
	if n := asked.Load(); n != 0 || l.until(keys).IsZero() {
		t.Errorf("%d requests to a stream that is off, pause until %v", n, l.until(keys))
	}
	m.noKeys.Store(false)
	l.wantLifted(keys)
	if s := l.logs.String(); strings.Contains(s, "not looked for") {
		t.Errorf("logged: %s", s)
	}
}

// Without a pause nothing asks for one to be lifted: not after an ordinary login, not at a start,
// and not for a consumer that is no agent's, paused or not.
func TestNothingIsLiftedWhereNothingWasPaused(t *testing.T) {
	l := newLiftLab(t, embedded(t))
	m := l.manager(liftPause)
	asked := l.pauseRequests()
	l.login(m, false)
	over := time.Now().Add(100 * time.Millisecond).UTC()
	foreign := named{BusStream, "foreign"}
	if err := m.api(l.ctx(), "$JS.API.CONSUMER.CREATE.BUS.foreign", map[string]any{"stream_name": BusStream, "action": "create",
		"config": pausedConfig{&nats.ConsumerConfig{Durable: "foreign", DeliverSubject: "elsewhere", AckPolicy: nats.AckNonePolicy}, &over}}, nil); err != nil {
		t.Fatal(err)
	}
	time.Sleep(200 * time.Millisecond)
	stop := l.run(l.manager(liftPause))
	l.run(m)
	time.Sleep(4 * liftEvery)
	stop()
	if n := asked.Load(); n != 0 {
		t.Errorf("%d requests to change a pause", n)
	}
	if l.until(foreign).IsZero() {
		t.Error("a consumer that is no agent's was touched")
	}
}

// LiftPauses ends with its context, also in the middle of a try, and lifts nothing afterwards.
func TestLiftPausesEndsWithItsContext(t *testing.T) {
	l := newLiftLab(t, embedded(t))
	m := l.manager(liftPause)
	l.login(m, true)
	unlock := m.lock("agent-a") // the tries wait for it
	stop := l.run(m)
	time.Sleep(2*liftPause + liftEvery)
	began := time.Now()
	stop()
	if d := time.Since(began); d > liftTimeout/2 {
		t.Errorf("ended only %v after its context", d)
	}
	unlock()
	time.Sleep(2 * liftEvery)
	for _, c := range agentConsumers {
		if l.until(c).IsZero() {
			t.Errorf("%s: lifted after the end", c.name)
		}
	}
}

// A login that holds the agent's lock while its consumer's old pause is looked at notes a newer
// one: the try that waited in vain leaves that note alone.
func TestATryThatWaitedInVainLeavesALoginsNewerPause(t *testing.T) {
	l := newLiftLab(t, embedded(t))
	m := l.manager(liftPause)
	c := agentConsumers[0]
	old := pause{agent: "agent-a", look: time.Now().Add(-time.Second), tries: liftTries}
	m.pauses[c] = old
	unlock := m.lock("agent-a")
	defer unlock()
	newer := time.Now().Add(time.Minute)
	m.notePause(c, "agent-a", newer)
	m.lift(l.ctx(), c, old)
	if p := m.pauses[c]; !p.look.Equal(newer) || p.tries != 0 {
		t.Fatalf("the login's newer pause became %+v", p)
	}
}

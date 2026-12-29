package callout

// #1363: a post is lost when a host logs in again while its old connection is dead
// but the server still counts it alive (until ping_interval × ping_max). The whole
// path on a real server: the real callout and consumer manager, a host that does
// what natsbus._open does (a hello with since, then its deliver subjects), and an
// old connection frozen by a dialer that stops reading and writing but keeps the
// socket open. The consumers are AckNone (RT-6.35): what the server writes to the
// dead socket counts as delivered, and a consumer made anew for the hello's since
// replays to the dead subscription alone, before the new one subscribes.
//
// The fix (RT-6.35 step 3a): the host says in its hello that its previous connection was
// lost (Hello.Lost), and the consumers this login makes anew start paused until the new
// connection has subscribed; the people's consumer has a since too (consumers.SinceHu). A
// host without the field (an older one) keeps today's loss, which the older-host test pins.

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// freezeConn is a client's socket that, once frozen, neither forwards what the
// server sends (a read in flight drops its bytes, the next ones block) nor sends
// anything (writes are swallowed), while the socket itself stays open: a host
// whose network went away without a FIN.
type freezeConn struct {
	net.Conn
	frozen atomic.Bool
	stop   chan struct{}
	once   sync.Once
}

func (c *freezeConn) Read(b []byte) (int, error) {
	if c.frozen.Load() {
		<-c.stop
		return 0, io.EOF
	}
	n, err := c.Conn.Read(b)
	if c.frozen.Load() {
		<-c.stop
		return 0, io.EOF
	}
	return n, err
}

func (c *freezeConn) Write(b []byte) (int, error) {
	if c.frozen.Load() {
		return len(b), nil
	}
	return c.Conn.Write(b)
}

func (c *freezeConn) Close() error {
	c.once.Do(func() { close(c.stop) })
	return c.Conn.Close()
}

type freezeDialer struct{ conn *freezeConn }

func (d *freezeDialer) Dial(network, address string) (net.Conn, error) {
	c, err := net.Dial(network, address)
	if err != nil {
		return nil, err
	}
	d.conn = &freezeConn{Conn: c, stop: make(chan struct{})}
	return d.conn, nil
}

// The server drops a dead client after about ping interval × (max pings + 1): long
// enough for the second login, its subscribes and the pause, short enough to wait it out.
const (
	lostPing     = 4 * time.Second
	lostPingsOut = 2
	lostPause    = 2 * time.Second   // the lab's PauseAfterLoss: well within the dead connection's life
	longestPause = lostPause * 3 / 2 // the people's and the direct messages' consumers' (Manager.pauseOf)
)

func lostLab(t *testing.T) *cl {
	c := newConsumerLabServer(t, func(cfg *consumers.Config) { cfg.PauseAfterLoss = lostPause },
		func(o *server.Options) { o.PingInterval, o.MaxPingsOut = lostPing, lostPingsOut })
	c.setup()
	c.liftPauses(c.mgr)
	return c
}

// liftPauses runs mgr's LiftPauses beside the logins, as the service does, until the test ends.
func (c *cl) liftPauses(mgr *consumers.Manager) {
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); mgr.LiftPauses(ctx) }()
	c.t.Cleanup(func() { cancel(); <-done })
}

// loginVia is c.login through a dialer.
func (c *cl) loginVia(owner string, host nkeys.KeyPair, hello Hello, d nats.CustomDialer) (*agent, error) {
	c.t.Helper()
	pub, _ := host.PublicKey()
	hello.Token = c.realm.Token(owner, nil)
	raw, _ := jsonMarshal(hello)
	a := &agent{name: DefaultNamePrefix + name(owner, pub, ""), owner: owner, errs: make(chan error, 16)}
	nc, err := nats.Connect(c.url, nats.Nkey(pub, host.Sign), nats.Token(string(raw)), nats.SetCustomDialer(d),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, err error) { a.errs <- err }), nats.MaxReconnects(0))
	if err != nil {
		return nil, err
	}
	c.t.Cleanup(nc.Close)
	a.nc = nc
	return a, nil
}

// lostCase is one consumer of the agent's: the subject a post comes in on, the
// deliver subject, the consumer, and the since key of the hello.
type lostCase struct {
	name, consumer, deliver, since string
	subject                        func(agent string) string
}

var lostCases = []lostCase{
	{name: "channel", consumer: "_ch_home", deliver: ".ch.home", since: "home",
		subject: func(string) string { return "bus.ch.home.agent-other" }},
	{name: "dm", consumer: "_dm", deliver: ".dm", since: "@dm",
		subject: func(a string) string { return "bus.dm." + a + ".agent-other" }},
	{name: "person", consumer: "_hu_home", deliver: ".hu.home", since: consumers.SinceHu + "home",
		subject: func(string) string { return "bus.hu.home.ann~k" }},
}

// lostHow is how connection A ends and what B's hello says: frozen (else closed cleanly
// before p2) and lost (the hello's Lost, which a host sends after a lost connection).
type lostHow struct{ frozen, lost bool }

// lostRun logs in connection A, has it receive p1, then either freezes A or closes it
// cleanly, publishes p2, logs in connection B for the same agent with since = p1's
// sequence, subscribes like _open, and returns what B received within the pause and 2 s.
func lostRun(t *testing.T, tc lostCase, how lostHow) (c *cl, b *agent, got []*nats.Msg, p2 uint64, bch chan *nats.Msg) {
	c = lostLab(t)
	host := newHost()
	d := &freezeDialer{}
	a, err := c.loginVia("alice", host, Hello{Home: "home"}, d)
	if err != nil {
		t.Fatal(err)
	}
	deliver := "deliver." + a.name + tc.deliver
	// _open subscribes the channel's, the people's and the direct messages' subjects
	subs := []string{"deliver." + a.name + ".ch.home", "deliver." + a.name + ".hu.home", "deliver." + a.name + ".dm"}
	ach := c.listen(a, subs...)
	p1 := c.publish(tc.subject(a.name), "p1")
	if m := take(ach, 500*time.Millisecond); !onlyOn(m, "p1", deliver) {
		t.Fatalf("A: p1 not delivered on %s: %d messages", deliver, len(m))
	}
	if how.frozen {
		d.conn.frozen.Store(true)
	} else {
		n := c.srv.NumClients()
		a.nc.Close()
		waitFor(t, "A gone from the server", func() bool { return c.srv.NumClients() < n })
	}
	p2 = c.publish(tc.subject(a.name), "p2")
	hello := Hello{Home: "home", Since: map[string]uint64{tc.since: p1}, Lost: how.lost}
	began := time.Now()
	if b, err = c.loginVia("alice", host, hello, &freezeDialer{}); err != nil {
		t.Fatal(err)
	}
	bch = c.listen(b, subs...) // listen's flush: the server has the subscriptions
	t.Logf("#1363 %s: from the login's start to B's last subscribe: %v", tc.name, time.Since(began))
	return c, b, take(bch, longestPause+2*time.Second), p2, bch
}

// onlyOn says whether msgs is the one message data, delivered on subject.
func onlyOn(msgs []*nats.Msg, data, subject string) bool {
	if len(msgs) != 1 {
		return false
	}
	return string(msgs[0].Data) == data && msgs[0].Sub.Subject == subject
}

func has(msgs []*nats.Msg, data string) bool { return count(msgs, data) > 0 }

func count(msgs []*nats.Msg, data string) (n int) {
	for _, m := range msgs {
		if string(m.Data) == data {
			n++
		}
	}
	return n
}

// pausedUntil is the consumer's pause_until as the server reports it (the client's
// legacy ConsumerInfo has none); zero when it is not paused.
func (c *cl) pausedUntil(consumer string) (until time.Time, created time.Time) {
	c.t.Helper()
	return c.pausedIn("BUS", consumer)
}

// pausedIn is pausedUntil for a consumer of stream.
func (c *cl) pausedIn(stream, consumer string) (until time.Time, created time.Time) {
	c.t.Helper()
	r, err := c.nc.Request("$JS.API.CONSUMER.INFO."+stream+"."+consumer, nil, 2*time.Second)
	if err != nil {
		c.t.Fatal(err)
	}
	var ci struct {
		Created time.Time `json:"created"`
		Config  struct {
			PauseUntil *time.Time `json:"pause_until"`
		} `json:"config"`
		Paused bool `json:"paused"`
	}
	if err := json.Unmarshal(r.Data, &ci); err != nil {
		c.t.Fatal(err)
	}
	if ci.Paused && ci.Config.PauseUntil != nil {
		until = *ci.Config.PauseUntil
	}
	return until, ci.Created
}

// The control: with the old connection closed cleanly before p2, the new login
// receives p2 on each consumer, and a hello without Lost (a scheduled renewal, the
// first login of a process) makes no consumer paused.
func TestLostPostsControlCleanCloseDelivers(t *testing.T) {
	for _, tc := range lostCases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			c, b, got, _, _ := lostRun(t, tc, lostHow{})
			if !has(got, "p2") {
				t.Fatalf("B did not receive p2 after a clean close: %d messages", len(got))
			}
			if until, _ := c.pausedUntil(b.name + tc.consumer); !until.IsZero() {
				t.Fatalf("a login without lost made %s paused until %v", tc.consumer, until)
			}
		})
	}
}

// #1363, fixed (RT-6.35 step 3a): with the old connection dead but still counted alive, a
// host that says its connection was lost gets p2 on the new connection on each consumer,
// the people's too: the consumer is made anew from the since, paused until the new
// connection has subscribed. The replay goes to both sockets; the new one reads it.
func TestLostPostsFrozenOldConnection1363(t *testing.T) {
	for _, tc := range lostCases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			c, b, got, p2, _ := lostRun(t, tc, lostHow{frozen: true, lost: true})
			ci := c.info("BUS", b.name+tc.consumer)
			if ci == nil {
				t.Fatalf("no consumer %s", b.name+tc.consumer)
			}
			t.Logf("#1363 %s: p2 is stream seq %d; B got %d messages; delivered stream seq %d, pending %d",
				tc.name, p2, len(got), ci.Delivered.Stream, ci.NumPending)
			if !has(got, "p2") {
				t.Fatalf("#1363 %s: B did not receive p2 (seq %d) after a lost connection", tc.name, p2)
			}
			if n := count(got, "p2"); n != 1 {
				t.Fatalf("#1363 %s: p2 %d times", tc.name, n)
			}
		})
	}
}

// An older host sends no Lost: its consumers are made anew unpaused, as before the fix, and
// with its old connection dead but counted alive p2 goes to the dead socket alone, also
// after the server dropped it (AckNone: it counts as delivered). This pins that the pause
// comes only with the hello's field.
func TestLostPostsAnOlderHostWithoutLostLosesAsBefore1363(t *testing.T) {
	for _, tc := range lostCases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			c, b, got, p2, bch := lostRun(t, tc, lostHow{frozen: true})
			if until, _ := c.pausedUntil(b.name + tc.consumer); !until.IsZero() {
				t.Fatalf("a hello without lost made %s paused until %v", tc.consumer, until)
			}
			c.waitFrozenDropped()
			got = append(got, take(bch, 2*time.Second)...)
			if has(got, "p2") {
				t.Fatalf("%s: an older host's login received p2: the pause came without Lost?", tc.name)
			}
			c.wantCountedDelivered(tc.name, b.name+tc.consumer, p2)
		})
	}
}

// waitFrozenDropped waits until the server drops the frozen connection: B and the lab's own
// connections (admin, service) stay.
func (c *cl) waitFrozenDropped() {
	c.t.Helper()
	n := c.srv.NumClients()
	deadline := time.Now().Add(lostPing*(lostPingsOut+2) + 5*time.Second)
	for c.srv.NumClients() >= n && time.Now().Before(deadline) {
		time.Sleep(100 * time.Millisecond)
	}
	if c.srv.NumClients() >= n {
		c.t.Fatalf("the server never dropped the frozen connection (%d clients)", n)
	}
}

// wantCountedDelivered fails unless the consumer counts p2 as delivered with nothing pending
// (AckNone: what went to a dead socket counts so).
func (c *cl) wantCountedDelivered(what, consumer string, p2 uint64) {
	c.t.Helper()
	ci := c.info("BUS", consumer)
	if ci.Delivered.Stream < p2 || ci.NumPending != 0 {
		c.t.Fatalf("%s: p2 (seq %d) is not counted as delivered: %+v", what, p2, ci.Delivered)
	}
}

// A consumer made paused stays as it is at the next login (a scheduled renewal without
// since or lost): same() does not see the pause as a different configuration, so the
// consumer is not made anew, and the renewal does not lift the pause either.
func TestAPausedConsumerIsKeptByTheNextLogin1363(t *testing.T) {
	c := lostLab(t)
	host := newHost()
	a, err := c.login("alice", host, Hello{Home: "home", Lost: true})
	if err != nil {
		t.Fatal(err)
	}
	until, created := c.pausedUntil(a.name + "_ch_home")
	if until.IsZero() {
		t.Fatal("a login with lost made no consumer paused")
	}
	if d := time.Until(until); d <= 0 || d > lostPause {
		t.Fatalf("paused for %v, want within %v", d, lostPause)
	}
	if _, err := c.login("alice", host, Hello{Home: "home"}); err != nil {
		t.Fatal(err)
	}
	again, created2 := c.pausedUntil(a.name + "_ch_home")
	if !created2.Equal(created) || !again.Equal(until) {
		t.Fatalf("the next login changed the paused consumer: created %v -> %v, paused until %v -> %v",
			created, created2, until, again)
	}
}

// A login after a lost connection makes the presence consumer anew paused (#1401, RT-6.38 step 2),
// also a new session's (here with "@presence" as well), like the channel's consumer of the same login.
func TestALostLoginMakesThePresenceConsumerPaused1401(t *testing.T) {
	c := lostLab(t)
	a, err := c.login("alice", newHost(), Hello{Home: "home", Lost: true, Since: map[string]uint64{"@presence": 1}})
	if err != nil {
		t.Fatal(err)
	}
	if until, created := c.pausedIn("PRESENCE", a.name+"_presence"); created.IsZero() || until.IsZero() {
		t.Fatalf("the presence consumer: created %v, paused until %v", created, until)
	}
	if until, _ := c.pausedUntil(a.name + "_ch_home"); until.IsZero() {
		t.Fatal("the channel's consumer of a lost login is not paused")
	}
}

// After a real login after a lost connection every pause is lifted at its end (RT-6.35 step 3a),
// with no more than the login service's documented JetStream rights.
func TestTheDocumentedRightsLiftEveryPauseOfALostLogin(t *testing.T) {
	c := newConsumerLabServer(t, nil, nil)
	c.setup()
	denied := make(chan error, 16)
	nc, err := nats.Connect(c.url, nats.UserInfo("jsmin", "pwd"),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, err error) { denied <- err }))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	mgr, err := consumers.New(nc, consumers.Config{Bus: "bus", Presence: "presence", Log: slogTo(c.logs), PauseAfterLoss: lostPause})
	if err != nil {
		t.Fatal(err)
	}
	c.svc.SetConsumers(mgr)
	c.liftPauses(mgr)
	a, err := c.login("alice", newHost(), Hello{Home: "home", Lost: true})
	if err != nil {
		t.Fatal(err)
	}
	all := map[string]string{"_ch_home": "BUS", "_hu_home": "BUS", "_dm": "BUS", "_presence": "PRESENCE", "_goals": "GOALS",
		"_trust": "TRUST", "_keys": "KEYS"}
	hasPause := func(consumer, stream string) bool {
		r, err := c.nc.Request("$JS.API.CONSUMER.INFO."+stream+"."+a.name+consumer, nil, 2*time.Second)
		if err != nil || strings.Contains(string(r.Data), `"error"`) {
			t.Fatalf("%s: %v %s", consumer, err, r.Data)
		}
		return strings.Contains(string(r.Data), `"pause_until"`)
	}
	for consumer, stream := range all {
		if !hasPause(consumer, stream) {
			t.Errorf("%s is not made paused", consumer)
		}
	}
	for consumer, stream := range all {
		waitUpTo(t, longestPause+3*time.Second, consumer+" lifted", func() bool { return !hasPause(consumer, stream) })
	}
	select {
	case err := <-denied:
		t.Fatalf("a right is missing: %v", err)
	default:
	}
}

// An older login service and a newer host (#1363): the service reads the hello with
// json.Unmarshal, which keeps no field it does not know, and its startsOf ignores a since
// key that is no channel of the credential (an older one knows no "@hu."). So a field and a
// since key this service does not know log in, with nothing paused or restarted: what an
// older service does with "lost" and "@hu.<channel>".
func TestAHelloWithAFieldAndASinceKeyThisServiceDoesNotKnowLogsIn1363(t *testing.T) {
	c := lostLab(t)
	host := newHost()
	pub, _ := host.PublicKey()
	raw := `{"token":` + strconv.Quote(c.realm.Token("alice", nil)) +
		`,"home":"home","later_field":true,"since":{"@later.home":3,"home":0}}`
	nc, err := nats.Connect(c.url, nats.Nkey(pub, host.Sign), nats.Token(raw), nats.MaxReconnects(0))
	if err != nil {
		t.Fatalf("a hello with an unknown field and since key was refused: %v", err)
	}
	t.Cleanup(nc.Close)
	agent := DefaultNamePrefix + name("alice", pub, "")
	if until, _ := c.pausedUntil(agent + "_ch_home"); !until.IsZero() {
		t.Fatal("an unknown field paused the consumer")
	}
}

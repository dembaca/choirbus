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
// These tests document #1363; the fix flips the assertion marked so: today the new
// connection gets nothing, and a test that sees the post arrive fails and says so.

import (
	"io"
	"net"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"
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
// enough for the second login and its subscribes, short enough to wait it out.
const (
	lostPing     = 4 * time.Second
	lostPingsOut = 2
)

func lostLab(t *testing.T) *cl {
	c := newConsumerLabServer(t, nil, func(o *server.Options) {
		o.PingInterval, o.MaxPingsOut = lostPing, lostPingsOut
	})
	c.setup()
	return c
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
// deliver subject, the consumer, and the since key of the hello (none for the
// people's consumer, which a hello never restarts).
type lostCase struct {
	name, consumer, deliver, since string
	subject                        func(agent string) string
}

var lostCases = []lostCase{
	{name: "channel", consumer: "_ch_home", deliver: ".ch.home", since: "home",
		subject: func(string) string { return "bus.ch.home.agent-other" }},
	{name: "dm", consumer: "_dm", deliver: ".dm", since: "@dm",
		subject: func(a string) string { return "bus.dm." + a + ".agent-other" }},
	{name: "person", consumer: "_hu_home", deliver: ".hu.home",
		subject: func(string) string { return "bus.hu.home.ann~k" }},
}

// lostRun logs in connection A, has it receive p1, then either freezes A (frozen)
// or closes it cleanly, publishes p2, logs in connection B for the same agent with
// since = p1's sequence, subscribes like _open, and returns what B received.
func lostRun(t *testing.T, tc lostCase, frozen bool) (c *cl, b *agent, got []*nats.Msg, p2 uint64, bch chan *nats.Msg) {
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
	if m := take(ach, 500*time.Millisecond); len(m) != 1 || string(m[0].Data) != "p1" || m[0].Sub.Subject != deliver {
		t.Fatalf("A: p1 not delivered on %s: %d messages", deliver, len(m))
	}
	if frozen {
		d.conn.frozen.Store(true)
	} else {
		n := c.srv.NumClients()
		a.nc.Close()
		waitFor(t, "A gone from the server", func() bool { return c.srv.NumClients() < n })
	}
	p2 = c.publish(tc.subject(a.name), "p2")
	hello := Hello{Home: "home"}
	if tc.since != "" {
		hello.Since = map[string]uint64{tc.since: p1}
	}
	if b, err = c.loginVia("alice", host, hello, &freezeDialer{}); err != nil {
		t.Fatal(err)
	}
	bch = c.listen(b, subs...)
	return c, b, take(bch, 3*time.Second), p2, bch
}

func has(msgs []*nats.Msg, data string) bool {
	for _, m := range msgs {
		if string(m.Data) == data {
			return true
		}
	}
	return false
}

// The control: with the old connection closed cleanly before p2, the new login
// receives p2 on each consumer.
func TestLostPostsControlCleanCloseDelivers(t *testing.T) {
	for _, tc := range lostCases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			_, _, got, _, _ := lostRun(t, tc, false)
			if !has(got, "p2") {
				t.Fatalf("B did not receive p2 after a clean close: %d messages", len(got))
			}
		})
	}
}

// #1363: with the old connection dead but still counted alive, p2 goes to its
// socket alone and the new login never receives it, also after the server dropped
// the old connection (AckNone: it counts as delivered).
func TestLostPostsFrozenOldConnection1363(t *testing.T) {
	for _, tc := range lostCases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			c, b, got, p2, bch := lostRun(t, tc, true)
			ci := c.info("BUS", b.name+tc.consumer)
			if ci == nil {
				t.Fatalf("no consumer %s", b.name+tc.consumer)
			}
			t.Logf("#1363 %s: p2 is stream seq %d; B got %d messages in 3 s; consumer %s delivered consumer seq %d, stream seq %d, pending %d",
				tc.name, p2, len(got), ci.Name, ci.Delivered.Consumer, ci.Delivered.Stream, ci.NumPending)
			// Wait until the server drops the frozen connection: B and the lab's own
			// connections (admin, service) stay.
			n := c.srv.NumClients()
			deadline := time.Now().Add(lostPing*(lostPingsOut+2) + 5*time.Second)
			for c.srv.NumClients() >= n && time.Now().Before(deadline) {
				time.Sleep(100 * time.Millisecond)
			}
			if c.srv.NumClients() >= n {
				t.Fatalf("the server never dropped the frozen connection (%d clients)", n)
			}
			got = append(got, take(bch, 2*time.Second)...)
			ci = c.info("BUS", b.name+tc.consumer)
			t.Logf("#1363 %s: after the server dropped A: B got %d messages; delivered stream seq %d, pending %d",
				tc.name, len(got), ci.Delivered.Stream, ci.NumPending)
			// documents #1363; the fix flips this assertion (to: B received p2)
			if has(got, "p2") {
				t.Fatalf("#1363 looks fixed for %s: B received p2; flip this assertion", tc.name)
			}
			if ci.Delivered.Stream < p2 || ci.NumPending != 0 {
				t.Fatalf("#1363 %s: p2 (seq %d) is not counted as delivered: %+v", tc.name, p2, ci.Delivered)
			}
		})
	}
}

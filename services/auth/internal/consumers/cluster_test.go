package consumers

import (
	"context"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// RT-6.45 (#1253): the replica count against a real three-node cluster of
// embedded servers, all on 127.0.0.1 (three free cluster ports picked per test,
// so two runs side by side do not collide), the store in t.TempDir(); every
// server is shut down and its ports checked closed at the end.

// freePorts picks n free ports on 127.0.0.1: listens on port 0 for all of them
// at once (so they differ), then releases them for the servers.
func freePorts(t *testing.T, n int) []int {
	t.Helper()
	var ls []net.Listener
	var ports []int
	for range n {
		l, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		ls = append(ls, l)
		ports = append(ports, l.Addr().(*net.TCPAddr).Port)
	}
	for _, l := range ls {
		_ = l.Close()
	}
	return ports
}

type threeNodes struct {
	mu    sync.Mutex
	srvs  []*server.Server
	urls  string
	ports []int
}

// startThree starts the first two nodes at once and the third late seconds
// later (0: at once, and the start waits for a meta leader and a stream of 3).
// With late > 0 it returns when the first two nodes take clients; the third
// comes by itself and joins c.servers(); every read of the nodes goes through servers(), under
// c.mu, since the late node appends meanwhile.
func startThree(t *testing.T, late time.Duration) *threeNodes {
	t.Helper()
	var routes []string
	cports := freePorts(t, 3)
	for _, p := range cports {
		routes = append(routes, fmt.Sprintf("nats://127.0.0.1:%d", p))
	}
	c := &threeNodes{}
	var third sync.WaitGroup
	// made before the cleanup below is registered, so their removal runs after the servers are down
	// (a T.TempDir made inside node() was removed first, while a server still wrote to it)
	dirs := []string{t.TempDir(), t.TempDir(), t.TempDir()}
	node := func(i int) {
		opts := &server.Options{
			ServerName: fmt.Sprintf("n%d", i+1), Host: "127.0.0.1", Port: -1, JetStream: true, StoreDir: dirs[i],
			NoLog: true, NoSigs: true,
			Cluster: server.ClusterOpts{Name: "cbtest", Host: "127.0.0.1", Port: cports[i]},
			Routes:  server.RoutesFromStr(strings.Join(routes, ",")),
		}
		srv, err := server.NewServer(opts)
		if err != nil {
			t.Error(err)
			return
		}
		c.mu.Lock()
		c.srvs = append(c.srvs, srv)
		c.ports = append(c.ports, cports[i])
		c.mu.Unlock()
		go srv.Start()
	}
	// registered first, so it runs last: every server is down and no port listens
	t.Cleanup(func() {
		third.Wait()
		c.mu.Lock()
		defer c.mu.Unlock()
		for _, s := range c.srvs {
			s.Shutdown()
			s.WaitForShutdown()
		}
		for i, s := range c.srvs {
			for _, addr := range []string{fmt.Sprintf("127.0.0.1:%d", c.ports[i]), s.ClientURL()[len("nats://"):]} {
				if conn, err := net.DialTimeout("tcp", addr, 200*time.Millisecond); err == nil {
					_ = conn.Close()
					t.Errorf("still listening: %s", addr)
				}
			}
		}
	})
	node(0)
	node(1)
	if late <= 0 {
		node(2)
	} else {
		third.Add(1)
		go func() {
			defer third.Done()
			time.Sleep(late)
			node(2)
		}()
	}
	var urls []string
	for _, s := range c.servers() {
		if !s.ReadyForConnections(10 * time.Second) {
			t.Fatal("a node is not ready")
		}
		urls = append(urls, s.ClientURL())
	}
	c.urls = strings.Join(urls, ",")
	if late > 0 {
		return c // the caller starts into a cluster that is not complete
	}
	c.waitReady(t)
	return c
}

// servers is a copy of the nodes started so far, taken under the lock: the late third node
// appends meanwhile.
func (c *threeNodes) servers() []*server.Server {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]*server.Server(nil), c.srvs...)
}

// waitReady waits for a meta leader (a request made before one is elected is
// dropped without an answer on an embedded cluster) and for a stream of 3.
func (c *threeNodes) waitReady(t *testing.T) {
	t.Helper()
	for end := time.Now().Add(30 * time.Second); ; time.Sleep(50 * time.Millisecond) {
		led := false
		for _, s := range c.servers() {
			led = led || s.JetStreamIsLeader()
		}
		if led {
			break
		}
		if time.Now().After(end) {
			t.Fatal("no meta leader within 30 s")
		}
	}
	nc := c.conn(t)
	js, _ := nc.JetStream()
	for end := time.Now().Add(30 * time.Second); ; time.Sleep(100 * time.Millisecond) {
		if _, err := js.AddStream(&nats.StreamConfig{Name: "PROBE", Subjects: []string{"probe.>"}, Replicas: 3}); err == nil {
			_ = js.DeleteStream("PROBE")
			break
		}
		if time.Now().After(end) {
			t.Fatal("no stream of 3 within 30 s")
		}
	}
}

func (c *threeNodes) conn(t *testing.T) *nats.Conn {
	t.Helper()
	nc, err := nats.Connect(c.urls, nats.MaxReconnects(-1), nats.ReconnectWait(100*time.Millisecond))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	return nc
}

func clusterCtx(t *testing.T) context.Context {
	t.Helper()
	c, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	t.Cleanup(cancel)
	return c
}

// peers is how many nodes a stream's or consumer's group has: the leader and its replicas.
func peers(cl *nats.ClusterInfo) int {
	if cl == nil {
		return 0
	}
	return 1 + len(cl.Replicas)
}

func TestACluster(t *testing.T) {
	// The third node starts late: the creation below begins before a meta leader
	// exists (no answer), goes on while a peer is offline (10005) and still ends at 3.
	late := 3*time.Second + time.Duration(rand.Int64N(int64(2*time.Second)))
	c := startThree(t, late)
	nc := c.conn(t)
	js, _ := nc.JetStream()
	rec := &logRecorder{}
	mk := func(replicas int) *Manager {
		m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(rec), Replicas: replicas})
		if err != nil {
			t.Fatal(err)
		}
		return m
	}
	ctx := clusterCtx(t)

	// Creation at 3 in a real cluster whose third node comes late.
	m3 := mk(3)
	began := time.Now()
	if err := m3.EnsureCoreStreams(ctx); err != nil {
		t.Fatalf("%v; log %v", err, rec.msgs)
	}
	if err := m3.EnsureGoals(ctx); err != nil {
		t.Fatal(err)
	}
	t.Logf("start took %s (third node after %s); %d waits, log %v", time.Since(began), late, rec.count("not ready yet"), rec.msgs)
	if rec.count("not ready yet") == 0 {
		t.Errorf("the start did not wait for anything")
	}
	for _, s := range []string{BusStream, PresenceStream, StatsStream, GoalsStream} {
		si, err := js.StreamInfo(s)
		if err != nil || si.Config.Replicas != 3 || peers(si.Cluster) != 3 {
			t.Fatalf("%s: %v %v\nlog %v %v", s, si, err, rec.msgs, rec.reasons)
		}
	}
	if rec.count("replicas refused") != 0 {
		t.Fatalf("a cluster refuses nothing: %v", rec.msgs)
	}

	// The update path against a real cluster: R1 to R3 by EnsureReplicas.
	m1 := mk(1)
	if err := m1.EnsureAskCards(ctx); err != nil {
		t.Fatal(err)
	}
	if si, err := js.StreamInfo(AskCardsStream); err != nil || si.Config.Replicas != 1 {
		t.Fatalf("ASKCARDS at 1: %+v %v", si, err)
	}
	// A message stored at 1 is still there at 3: the update changes the count alone.
	before, err := js.StreamInfo(AskCardsStream)
	if err != nil || len(before.Config.Subjects) == 0 {
		t.Fatalf("ASKCARDS subjects: %+v %v", before, err)
	}
	subject := strings.NewReplacer("*", "x", ">", "x.x.1").Replace(before.Config.Subjects[0])
	// the stream takes no acks (no_ack): a plain publish, then wait until it is stored
	if err := nc.Publish(subject, []byte(`{"card":1}`)); err != nil {
		t.Fatalf("publish to %s: %v", subject, err)
	}
	for stored := time.Now().Add(10 * time.Second); ; {
		if si, err := js.StreamInfo(AskCardsStream); err == nil && si.State.Msgs == 1 {
			break
		}
		if time.Now().After(stored) {
			t.Fatalf("the message to %s was not stored at 1", subject)
		}
		time.Sleep(100 * time.Millisecond)
	}
	m3.EnsureReplicas(ctx, []string{AskCardsStream})
	deadline := time.Now().Add(20 * time.Second)
	for {
		si, err := js.StreamInfo(AskCardsStream)
		if err == nil && si.Config.Replicas == 3 && peers(si.Cluster) == 3 {
			if si.State.Msgs != 1 {
				t.Fatalf("ASKCARDS at 3 holds %d messages, not the one stored at 1", si.State.Msgs)
			}
			if got, err := js.GetMsg(AskCardsStream, si.State.FirstSeq); err != nil || string(got.Data) != `{"card":1}` {
				t.Fatalf("ASKCARDS at 3: the message stored at 1 reads %+v %v", got, err)
			}
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("ASKCARDS did not reach 3: %+v %v; log %v", si, err, rec.msgs)
		}
		time.Sleep(100 * time.Millisecond)
	}

	// Part A: the login service gives its durable consumers no count: the
	// in-memory metrics consumer reports 0 (CONSUMER.INFO does for a consumer made
	// without one) and is placed on 3 nodes as its stream is (TestAPlainDurable...).
	if err := m3.EnsureMetrics(ctx); err != nil {
		t.Fatal(err)
	}
	ci, err := js.ConsumerInfo(PresenceStream, MetricsPresenceName)
	if err != nil || ci.Config.Replicas != 0 || peers(ci.Cluster) != 3 || !ci.Config.MemoryStorage {
		t.Fatalf("metrics consumer: %+v %v", ci, err)
	}
	if err := m3.EnsureMetrics(ctx); err != nil || rec.count("made anew") != 0 {
		t.Fatalf("a second ensure keeps it: %v %v", err, rec.msgs)
	}

	// It still delivers after the node it leads on is shut down.
	sub, err := c.conn(t).SubscribeSync(MetricsDeliver("presence"))
	if err != nil {
		t.Fatal(err)
	}
	// the streams keep no_ack: a publish is not answered, so plain publishes
	if err := nc.Publish("presence.a.one", []byte("1")); err != nil {
		t.Fatal(err)
	}
	if _, err := sub.NextMsg(10 * time.Second); err != nil {
		ci2, e2 := js.ConsumerInfo(PresenceStream, MetricsPresenceName)
		t.Fatalf("before: %v; info %+v %v cluster %+v", err, ci2, e2, ci2.Cluster)
	}
	var down *server.Server
	for _, s := range c.servers() {
		if s.Name() == ci.Cluster.Leader {
			down = s
		}
	}
	if down == nil {
		t.Fatalf("leader %q is no node", ci.Cluster.Leader)
	}
	down.Shutdown()
	down.WaitForShutdown()
	deadline = time.Now().Add(30 * time.Second)
	for i := 0; ; i++ {
		if err := nc.Publish("presence.a.two", []byte("2")); err == nil {
			if msg, err := sub.NextMsg(2 * time.Second); err == nil && string(msg.Data) == "2" {
				break
			}
		}
		if time.Now().After(deadline) {
			t.Fatalf("the consumer is silent after its leader %s went down", down.Name())
		}
	}
}

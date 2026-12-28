package consumers

import (
	"context"
	"fmt"
	"log/slog"
	"net"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// RT-6.45 (#1253): the replica count against a real three-node cluster of
// embedded servers, all on 127.0.0.1 (cluster ports 24701 to 24703), the
// store in t.TempDir(); every server is shut down and its ports checked closed at the end.

const clusterBase = 24701

type threeNodes struct {
	srvs []*server.Server
	urls string
}

func startThree(t *testing.T) *threeNodes {
	t.Helper()
	var routes []string
	for i := range 3 {
		routes = append(routes, fmt.Sprintf("nats://127.0.0.1:%d", clusterBase+i))
	}
	c := &threeNodes{}
	var ports []int
	for i := range 3 {
		opts := &server.Options{
			ServerName: fmt.Sprintf("n%d", i+1), Host: "127.0.0.1", Port: -1, JetStream: true, StoreDir: t.TempDir(),
			NoLog: true, NoSigs: true,
			Cluster: server.ClusterOpts{Name: "cbtest", Host: "127.0.0.1", Port: clusterBase + i},
			Routes:  server.RoutesFromStr(strings.Join(routes, ",")),
		}
		srv, err := server.NewServer(opts)
		if err != nil {
			t.Fatal(err)
		}
		go srv.Start()
		c.srvs = append(c.srvs, srv)
		ports = append(ports, clusterBase+i)
	}
	// registered first, so it runs last: every server is down and no port listens
	t.Cleanup(func() {
		for _, s := range c.srvs {
			s.Shutdown()
			s.WaitForShutdown()
		}
		for i, s := range c.srvs {
			for _, addr := range []string{fmt.Sprintf("127.0.0.1:%d", ports[i]), s.ClientURL()[len("nats://"):]} {
				if conn, err := net.DialTimeout("tcp", addr, 200*time.Millisecond); err == nil {
					_ = conn.Close()
					t.Errorf("still listening: %s", addr)
				}
			}
		}
	})
	var urls []string
	for _, s := range c.srvs {
		if !s.ReadyForConnections(10 * time.Second) {
			t.Fatal("a node is not ready")
		}
		urls = append(urls, s.ClientURL())
	}
	c.urls = strings.Join(urls, ",")
	// A request made before the meta leader is elected is dropped without an answer on an
	// embedded cluster (measured: it waits out its whole context), so the test waits for one.
	for end := time.Now().Add(30 * time.Second); ; time.Sleep(50 * time.Millisecond) {
		if c.srvs[0].JetStreamIsLeader() || c.srvs[1].JetStreamIsLeader() || c.srvs[2].JetStreamIsLeader() {
			break
		}
		if time.Now().After(end) {
			t.Fatal("no meta leader within 30 s")
		}
	}
	// The leader is elected before every peer is online (measured: a creation at 3 is then
	// refused with 400/10005 "no suitable peers for placement, peer offline"): probe until one is made.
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
	return c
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
	c := startThree(t)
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

	// Creation at 3 in a real cluster, with the nodes there.
	m3 := mk(3)
	if err := m3.EnsureCoreStreams(ctx); err != nil {
		t.Fatal(err)
	}
	if err := m3.EnsureGoals(ctx); err != nil {
		t.Fatal(err)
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
	m3.EnsureReplicas(ctx, []string{AskCardsStream})
	deadline := time.Now().Add(20 * time.Second)
	for {
		si, err := js.StreamInfo(AskCardsStream)
		if err == nil && si.Config.Replicas == 3 && peers(si.Cluster) == 3 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("ASKCARDS did not reach 3: %+v %v; log %v", si, err, rec.msgs)
		}
		time.Sleep(100 * time.Millisecond)
	}

	// CONSUMER.INFO reports num_replicas 0 for a consumer made without one,
	// though it is placed as its stream is: a comparison is against what was set.
	plain, err := js.AddConsumer(StatsStream, &nats.ConsumerConfig{Durable: "plain", DeliverSubject: "deliver.plain",
		AckPolicy: nats.AckNonePolicy, MemoryStorage: true})
	if err != nil {
		t.Fatal(err)
	}
	if plain.Config.Replicas != 0 {
		t.Fatalf("a consumer made without a count reports %d, not 0", plain.Config.Replicas)
	}
	if got := peers(plain.Cluster); got != 3 {
		t.Logf("a durable memory consumer without a count has %d nodes", got)
	}

	// Part A: the in-memory consumer has 3 nodes, reports 3, and is the same to the check.
	if err := m3.EnsureMetrics(ctx); err != nil {
		t.Fatal(err)
	}
	ci, err := js.ConsumerInfo(PresenceStream, MetricsPresenceName)
	if err != nil || ci.Config.Replicas != 3 || peers(ci.Cluster) != 3 || !ci.Config.MemoryStorage {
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
	for _, s := range c.srvs {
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

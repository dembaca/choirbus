package app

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
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// RT-6.45 (#1253): the start's own order (startStreams, Stats.Update, the metrics
// consumers, the directory bucket, then the replica step beside the service) against
// a real three-node cluster of embedded servers on 127.0.0.1 (three free ports): a
// change of the count from 1 to 3 and back to 1, data kept. What it leaves out is
// RunCallout's Keycloak, callout and admin parts, and the notices bucket.

func orderCluster(t *testing.T) *nats.Conn {
	t.Helper()
	var ls []net.Listener
	var ports []int
	for range 3 {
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
	var routes []string
	for _, p := range ports {
		routes = append(routes, fmt.Sprintf("nats://127.0.0.1:%d", p))
	}
	var srvs []*server.Server
	var urls []string
	for i := range 3 {
		srv, err := server.NewServer(&server.Options{ServerName: fmt.Sprintf("o%d", i+1), Host: "127.0.0.1", Port: -1,
			JetStream: true, StoreDir: t.TempDir(), NoLog: true, NoSigs: true,
			Cluster: server.ClusterOpts{Name: "cborder", Host: "127.0.0.1", Port: ports[i]},
			Routes:  server.RoutesFromStr(strings.Join(routes, ","))})
		if err != nil {
			t.Fatal(err)
		}
		srvs = append(srvs, srv)
		go srv.Start()
	}
	t.Cleanup(func() {
		for _, s := range srvs {
			s.Shutdown()
			s.WaitForShutdown()
		}
		for _, p := range ports {
			if c, err := net.DialTimeout("tcp", fmt.Sprintf("127.0.0.1:%d", p), 200*time.Millisecond); err == nil {
				_ = c.Close()
				t.Errorf("still listening: %d", p)
			}
		}
	})
	for _, s := range srvs {
		if !s.ReadyForConnections(10 * time.Second) {
			t.Fatal("a node is not ready")
		}
		urls = append(urls, s.ClientURL())
	}
	nc, err := nats.Connect(strings.Join(urls, ","), nats.MaxReconnects(-1))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	js, _ := nc.JetStream()
	for end := time.Now().Add(40 * time.Second); ; time.Sleep(100 * time.Millisecond) {
		if _, err := js.AddStream(&nats.StreamConfig{Name: "PROBE", Subjects: []string{"probe.>"}, Replicas: 3}); err == nil {
			_ = js.DeleteStream("PROBE")
			return nc
		}
		if time.Now().After(end) {
			t.Fatal("no stream of 3 within 40 s")
		}
	}
}

// startOnce is RunCallout's JetStream part in its order for the setting replicas;
// the service itself is a stand-in that waits for the end of ctx. It returns once the
// replica step has had its say (the step's end is its context's: wait is how long).
func startOnce(t *testing.T, nc *nats.Conn, replicas int, wait func()) {
	t.Helper()
	log := slog.New(slog.DiscardHandler)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	startCtx, cancelStart := context.WithTimeout(ctx, startTimeout(replicas))
	defer cancelStart()
	mgr, err := consumers.New(nc, consumers.Config{Bus: "bus", Presence: "presence", Replicas: replicas, Log: log})
	if err != nil {
		t.Fatal(err)
	}
	stop, err := startStreams(ctx, startCtx, mgr, log)
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	if err := mgr.Stats().Update(startCtx); err != nil {
		t.Fatal(err)
	}
	if err := mgr.EnsureMetrics(startCtx); err != nil {
		t.Fatal(err)
	}
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := directory.OpenReplicas(startCtx, js, directory.DefaultBucket, false, replicas, log); err != nil {
		t.Fatal(err)
	}
	names := ownStreams("")
	ended := make(chan error, 1)
	go func() {
		ended <- serveBeside(ctx, func(c context.Context) error { <-c.Done(); return nil }, replicaStep(mgr, names))
	}()
	wait()
	cancel()
	if err := <-ended; err != nil {
		t.Fatal(err)
	}
}

// counts reads each stream's replica count and nodes; present ones only.
func counts(js nats.JetStreamContext, names []string) map[string][2]int {
	out := map[string][2]int{}
	for _, n := range names {
		if si, err := js.StreamInfo(n); err == nil {
			nodes := 0
			if si.Cluster != nil {
				nodes = 1 + len(si.Cluster.Replicas)
			}
			out[n] = [2]int{si.Config.Replicas, nodes}
		}
	}
	return out
}

func allAt(js nats.JetStreamContext, names []string, want int) (bool, map[string][2]int) {
	got := counts(js, names)
	ok := len(got) > 0
	for _, c := range got {
		if c[0] != want || c[1] != want {
			ok = false
		}
	}
	return ok, got
}

func TestTheStartOrderChangesTheCountFromOneToThreeAndBack(t *testing.T) {
	nc := orderCluster(t)
	js, _ := nc.JetStream()
	names := ownStreams("")
	reach := func(want int) {
		t.Helper()
		var got map[string][2]int
		for end := time.Now().Add(60 * time.Second); time.Now().Before(end); time.Sleep(200 * time.Millisecond) {
			var ok bool
			if ok, got = allAt(js, names, want); ok {
				return
			}
		}
		t.Fatalf("not every stream at %d: %v", want, got)
	}
	settle := func(want int) func() { // the step is done once every stream is at want
		return func() { reach(want) }
	}

	// 1: everything made with 1
	startOnce(t, nc, 1, settle(1))
	if got := counts(js, names); len(got) < 8 {
		t.Fatalf("the start made too little: %v", got)
	}
	// data to keep: lines on BUS and a key of the directory
	for i := range 5 {
		if err := nc.Publish(fmt.Sprintf("bus.t.%d", i), []byte("x")); err != nil {
			t.Fatal(err)
		}
	}
	kv, err := js.KeyValue(directory.DefaultBucket)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := kv.Put("keep", []byte("me")); err != nil {
		t.Fatal(err)
	}
	waitMsgs := func(n uint64) {
		t.Helper()
		for end := time.Now().Add(20 * time.Second); ; time.Sleep(100 * time.Millisecond) {
			if si, err := js.StreamInfo("BUS"); err == nil && si.State.Msgs >= n {
				return
			}
			if time.Now().After(end) {
				t.Fatal("BUS lacks its lines")
			}
		}
	}
	waitMsgs(5)

	// 1 to 3 through the start order: the replica step beside the service does it
	startOnce(t, nc, 3, settle(3))
	// the durable consumers made while the streams were at 1 (the bridge's presence
	// consumer, the console's metrics consumers) follow their stream up, a little later
	for _, c := range [][2]string{{"PRESENCE", consumers.BridgePresenceConsumer}, {"PRESENCE", consumers.MetricsPresenceName},
		{"STATS", consumers.MetricsStatsName}} {
		var nodes int
		for end := time.Now().Add(30 * time.Second); ; time.Sleep(250 * time.Millisecond) {
			ci, err := js.ConsumerInfo(c[0], c[1])
			if err != nil {
				t.Fatal(err)
			}
			if nodes = 1 + len(ci.Cluster.Replicas); nodes == 3 {
				break
			}
			if time.Now().After(end) {
				t.Fatalf("consumer %s of %s stays on %d node after the stream went to 3", c[1], c[0], nodes)
			}
		}
	}

	// 3 back to 1: data kept
	startOnce(t, nc, 1, settle(1))
	if si, err := js.StreamInfo("BUS"); err != nil || si.State.Msgs < 5 {
		t.Fatalf("BUS after 3 to 1: %+v %v", si, err)
	}
	if e, err := kv.Get("keep"); err != nil || string(e.Value()) != "me" {
		t.Fatalf("the directory's key after 3 to 1: %v %v", e, err)
	}
}

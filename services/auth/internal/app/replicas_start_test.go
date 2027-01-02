package app

import (
	"context"
	"encoding/json"
	"log/slog"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// RT-6.45 (#1253): the replica step runs beside the service, never before it:
// a JetStream user without $JS.API.STREAM.UPDATE.<name> must not hold the logins
// back for the step's waits.
func TestTheReplicaStepRunsBesideTheServiceAndEndsWithIt(t *testing.T) {
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	// a stream of one node, and an update that is never answered
	var updates atomic.Int32
	info, _ := json.Marshal(map[string]any{"config": map[string]any{"name": "BUS", "num_replicas": 1}})
	if _, err := nc.Subscribe("$JS.API.STREAM.INFO.*", func(m *nats.Msg) { _ = m.Respond(info) }); err != nil {
		t.Fatal(err)
	}
	if _, err := nc.Subscribe("$JS.API.STREAM.UPDATE.*", func(*nats.Msg) { updates.Add(1) }); err != nil {
		t.Fatal(err)
	}
	mgr, err := consumers.New(nc, consumers.Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler), Replicas: 3})
	if err != nil {
		t.Fatal(err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	ensure := func(c context.Context) { mgr.EnsureReplicas(c, []string{"BUS"}) }
	serve := func(c context.Context) error { // stands for the callout: answers a request
		sub, err := nc.Subscribe("login.test", func(m *nats.Msg) { _ = m.Respond([]byte("ok")) })
		if err != nil {
			return err
		}
		<-c.Done()
		return sub.Unsubscribe()
	}
	ended := make(chan error, 1)
	go func() { ended <- serveBeside(ctx, serve, ensure) }()

	// the service answers within a second while the update still waits for its answer
	var answered bool
	for end := time.Now().Add(time.Second); time.Now().Before(end) && !answered; time.Sleep(10 * time.Millisecond) {
		if m, err := nc.Request("login.test", nil, 100*time.Millisecond); err == nil && string(m.Data) == "ok" {
			answered = true
		}
	}
	if !answered {
		t.Fatal("no login answered within a second: the replica step holds the service back")
	}
	if updates.Load() == 0 {
		t.Fatal("the update was not asked yet: the test proves nothing")
	}
	select {
	case err := <-ended:
		t.Fatalf("ended with the step still waiting: %v", err)
	default:
	}
	// shutdown cancels the step: no wait of its 5 s
	began := time.Now()
	cancel()
	select {
	case err := <-ended:
		if err != nil {
			t.Fatal(err)
		}
		if d := time.Since(began); d > 2*time.Second {
			t.Fatalf("shutdown took %v", d)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("shutdown did not end the replica step")
	}
}

package consumers

import (
	"bytes"
	"context"
	"log/slog"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// 0.120.0: the files are the bridge's own, which the operator used; the login service makes the
// two buckets and the presence consumer when missing and leaves what is there.
func TestTheBridgeFilesAreTheBridgesOwn(t *testing.T) {
	for _, f := range [][2]string{{"bridge_bucket.json", "bucket.json"}, {"bridge_seen_bucket.json", "seen_bucket.json"}} {
		mine, err := os.ReadFile(f[0])
		if err != nil {
			t.Fatal(err)
		}
		theirs, err := os.ReadFile("../../../bridge/internal/store/" + f[1])
		if err != nil {
			t.Fatal(err)
		}
		if !bytes.Equal(mine, theirs) {
			t.Errorf("%s differs from services/bridge/internal/store/%s: copy it", f[0], f[1])
		}
	}
}

func TestTheLoginServiceMakesTheBridgesResources(t *testing.T) {
	nc := embedded(t)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := m.EnsureCoreStreams(ctx); err != nil {
		t.Fatal(err)
	}
	m.EnsureBridgeResources(ctx)
	for _, name := range []string{"KV_BUS_BRIDGE", "KV_BUS_BRIDGE_SEEN"} {
		si, err := m.js.StreamInfo(name)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if si.Config.AllowDirect || !si.Config.AllowRollup || si.Config.Storage != nats.FileStorage {
			t.Errorf("%s: %+v", name, si.Config)
		}
	}
	ci, err := m.js.ConsumerInfo(PresenceStream, BridgePresenceConsumer)
	if err != nil {
		t.Fatal(err)
	}
	c := ci.Config
	if c.DeliverSubject != "deliver.bridge.presence" || c.AckPolicy != nats.AckNonePolicy ||
		c.DeliverPolicy != nats.DeliverLastPerSubjectPolicy || c.FilterSubject != "presence.*.*" {
		t.Errorf("consumer %+v", c)
	}
	// A second start changes nothing, and an operator's own consumer of the name is kept.
	before, _ := m.js.StreamInfo("KV_BUS_BRIDGE")
	m.EnsureBridgeResources(ctx)
	after, _ := m.js.StreamInfo("KV_BUS_BRIDGE")
	if before.Created != after.Created || before.Config.MaxBytes != after.Config.MaxBytes {
		t.Error("a second start changed the bucket")
	}
}

// A bucket that is there, made by the operator with other settings, is left as it is: the bridge
// checks it. A server that answers nothing (the JetStream user lacks the rights, or there is no
// JetStream) makes the service say which rights are missing, once, and does not fail the start.
func TestTheBridgesResourcesLeaveWhatIsThereAndNeverFailTheStart(t *testing.T) {
	nc := embedded(t)
	var logs bytes.Buffer
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.NewTextHandler(&logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := m.EnsureCoreStreams(ctx); err != nil {
		t.Fatal(err)
	}
	if _, err := m.js.AddStream(&nats.StreamConfig{Name: "KV_BUS_BRIDGE", Subjects: []string{"$KV.BUS_BRIDGE.>"},
		MaxBytes: 1 << 20, AllowDirect: true}); err != nil {
		t.Fatal(err)
	}
	m.EnsureBridgeResources(ctx)
	si, err := m.js.StreamInfo("KV_BUS_BRIDGE")
	if err != nil || si.Config.MaxBytes != 1<<20 || !si.Config.AllowDirect {
		t.Errorf("the operator's bucket was changed: %+v %v", si.Config, err)
	}
	if !strings.Contains(logs.String(), "bridge bucket left as it is") || !strings.Contains(logs.String(), "direct get") {
		t.Errorf("no warning for the unsafe bucket: %s", logs.String())
	}
	// An operator's presence consumer with another filter is kept and said so.
	if err := m.js.DeleteConsumer(PresenceStream, BridgePresenceConsumer); err != nil {
		t.Fatal(err)
	}
	if _, err := m.js.AddConsumer(PresenceStream, &nats.ConsumerConfig{Durable: BridgePresenceConsumer,
		DeliverSubject: "deliver.bridge.presence", AckPolicy: nats.AckNonePolicy,
		DeliverPolicy: nats.DeliverLastPerSubjectPolicy, FilterSubject: "presence.x.*"}); err != nil {
		t.Fatal(err)
	}
	logs.Reset()
	m.EnsureBridgeResources(ctx)
	if !strings.Contains(logs.String(), "bridge consumer left as it is") {
		t.Errorf("no warning for the other consumer: %s", logs.String())
	}
	ci, err := m.js.ConsumerInfo(PresenceStream, BridgePresenceConsumer)
	if err != nil || ci.Config.FilterSubject != "presence.x.*" {
		t.Errorf("the operator's consumer was changed: %+v %v", ci, err)
	}
	// The shapes the bridge refuses are named (the list of store.checkShape).
	for want, c := range map[string]map[string]any{
		"sources":     {"sources": []any{map[string]any{"name": "X"}}, "subjects": []any{"$KV.B.>"}, "deny_delete": true},
		"mirror":      {"mirror": map[string]any{"name": "X"}, "subjects": []any{"$KV.B.>"}, "deny_delete": true},
		"republishes": {"republish": map[string]any{"src": ">"}, "subjects": []any{"$KV.B.>"}, "deny_delete": true},
		"transforms":  {"subject_transform": map[string]any{"src": ">"}, "subjects": []any{"$KV.B.>"}, "deny_delete": true},
		"subjects":    {"subjects": []any{"$KV.B.>", "bus.x"}, "deny_delete": true},
		"deny_delete": {"subjects": []any{"$KV.B.>"}, "deny_delete": false},
	} {
		if got := unsafeBridgeBucket("KV_B", c); !strings.Contains(got, want) {
			t.Errorf("%s: %q", want, got)
		}
	}
	if got := unsafeBridgeBucket("KV_B", map[string]any{"subjects": []any{"$KV.B.>"}, "deny_delete": true}); got != "" {
		t.Errorf("a safe bucket: %q", got)
	}

	// No answer: a server without JetStream.
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	plain, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(plain.Close)
	logs.Reset()
	m2, err := New(plain, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.NewTextHandler(&logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
	m2.EnsureBridgeResources(ctx)
	if n := strings.Count(logs.String(), "bridge resource not made"); n != 1 ||
		!strings.Contains(logs.String(), "$JS.API.STREAM.CREATE.KV_BUS_BRIDGE") {
		t.Errorf("the line says %d times: %s", n, logs.String())
	}
}

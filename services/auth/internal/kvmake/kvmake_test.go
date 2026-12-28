package kvmake

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/jsready"
)

// RT-6.45 (#1253): a bucket is made with the count, waits for a cluster that
// is still starting, and falls back to 1 only for an answer that refuses the count.

// fakeCreate answers STREAM.CREATE.KV_B from a script: each entry is an
// err_code (0: success), the last repeating; it records num_replicas.
func fakeCreate(t *testing.T, script ...int) (jetstream.JetStream, *[]int) {
	t.Helper()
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
	var mu sync.Mutex
	var seen []int
	var made []byte
	if _, err := nc.Subscribe("$JS.API.INFO", func(m *nats.Msg) {
		_ = m.Respond([]byte(`{"memory":0,"storage":0,"api":{"total":0,"errors":0,"level":4},"limits":{}}`))
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := nc.Subscribe("$JS.API.STREAM.CREATE.KV_B", func(m *nats.Msg) {
		var c struct {
			Replicas int `json:"num_replicas"`
		}
		_ = json.Unmarshal(m.Data, &c)
		mu.Lock()
		code := script[min(len(seen), len(script)-1)]
		seen = append(seen, c.Replicas)
		made = m.Data
		mu.Unlock()
		out := map[string]any{"config": json.RawMessage(m.Data), "created": time.Now()}
		if code != 0 {
			out = map[string]any{"error": map[string]any{"code": 503, "err_code": code, "description": "answer " + string(rune('0'+code%10))}}
		}
		b, _ := json.Marshal(out)
		_ = m.Respond(b)
	}); err != nil {
		t.Fatal(err)
	}
	// whatever the client reads back after a creation: the stream it asked for
	if _, err := nc.Subscribe("$JS.API.STREAM.INFO.KV_B", func(m *nats.Msg) {
		mu.Lock()
		defer mu.Unlock()
		b, _ := json.Marshal(map[string]any{"config": json.RawMessage(made), "created": time.Now()})
		_ = m.Respond(b)
	}); err != nil {
		t.Fatal(err)
	}
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	return js, &seen
}

func fastWait(t *testing.T) {
	t.Helper()
	b, f, m := jsready.Budget, jsready.First, jsready.Max
	jsready.Budget, jsready.First, jsready.Max = 3*time.Second, time.Millisecond, 4*time.Millisecond
	t.Cleanup(func() { jsready.Budget, jsready.First, jsready.Max = b, f, m })
}

func TestABucketWaitsForAClusterThatIsStarting(t *testing.T) {
	fastWait(t)
	js, seen := fakeCreate(t, 10008, 10008, 0)
	var buf bytes.Buffer
	_, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil)))
	if err != nil {
		t.Fatal(err)
	}
	if len(*seen) != 3 || (*seen)[0] != 3 || (*seen)[2] != 3 {
		t.Fatalf("three tries, every one at 3: %v", *seen)
	}
	if strings.Count(buf.String(), "JetStream is not ready yet") != 2 || strings.Contains(buf.String(), "refused") {
		t.Fatalf("log:\n%s", buf.String())
	}
}

func TestABucketOfOneReplicaWaitsToo(t *testing.T) {
	fastWait(t)
	js, seen := fakeCreate(t, 10008, 0)
	if _, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 0, nil); err != nil || len(*seen) != 2 {
		t.Fatalf("%v %v", err, *seen)
	}
}

func TestABucketThatNeverGetsReadyFailsClearly(t *testing.T) {
	fastWait(t)
	jsready.Budget = 40 * time.Millisecond
	js, seen := fakeCreate(t, 10008)
	_, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, nil)
	if err == nil || !strings.Contains(err.Error(), "still not ready") || len(*seen) < 2 {
		t.Fatalf("%v after %d", err, len(*seen))
	}
}

func TestABucketRefusedAtThreeFallsBackToOneWithoutWaiting(t *testing.T) {
	fastWait(t)
	js, seen := fakeCreate(t, 10074, 0)
	var buf bytes.Buffer
	if _, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil))); err != nil {
		t.Fatal(err)
	}
	if len(*seen) != 2 || (*seen)[0] != 3 || (*seen)[1] != 1 || strings.Contains(buf.String(), "not ready") {
		t.Fatalf("%v\n%s", *seen, buf.String())
	}
}

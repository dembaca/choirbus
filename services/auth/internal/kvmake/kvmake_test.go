package kvmake

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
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
	oneOK := oneCopyWorks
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
		if oneOK && c.Replicas == 1 {
			code = 0
		}
		if oneCopyAnswer != 0 && c.Replicas == 1 {
			code = oneCopyAnswer
		}
		seen = append(seen, c.Replicas)
		made = m.Data
		mu.Unlock()
		if code < 0 {
			return // no answer
		}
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

// oneCopyWorks makes the fake answer a creation with 1 copy with success, whatever the script says.
var oneCopyWorks bool

// oneCopyAnswer, when set, is the err_code the fake gives a creation with 1 copy.
var oneCopyAnswer int

func fastWait(t *testing.T) {
	t.Helper()
	b, f, m, a := jsready.Budget, jsready.First, jsready.Max, jsready.Attempt
	jsready.Budget, jsready.First, jsready.Max, jsready.Attempt = 3*time.Second, time.Millisecond, 4*time.Millisecond, 150*time.Millisecond
	t.Cleanup(func() { jsready.Budget, jsready.First, jsready.Max, jsready.Attempt = b, f, m, a })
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

// Finding 1: no answer before a meta leader is waited for at 3, each try on its own timeout.
func TestABucketWaitsForNoAnswerInAConfiguredCluster(t *testing.T) {
	fastWait(t)
	js, seen := fakeCreate(t, -1, -1, 0)
	var buf bytes.Buffer
	start := time.Now()
	if _, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil))); err != nil {
		t.Fatalf("%v\n%s", err, buf.String())
	}
	if len(*seen) != 3 || (*seen)[2] != 3 || time.Since(start) > 2*time.Second || strings.Count(buf.String(), "not ready yet") != 2 {
		t.Fatalf("%v in %s\n%s", *seen, time.Since(start), buf.String())
	}
}

// Finding 2: a peer that is offline (10005) is waited for ...
func TestABucketWaitsForAnOfflinePeer(t *testing.T) {
	fastWait(t)
	js, seen := fakeCreate(t, 10005, 10005, 0)
	var buf bytes.Buffer
	if _, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil))); err != nil {
		t.Fatal(err)
	}
	if len(*seen) != 3 || (*seen)[2] != 3 || strings.Contains(buf.String(), "refused") {
		t.Fatalf("%v\n%s", *seen, buf.String())
	}
}

// ... and when the budget is spent the bucket has 1 copy and the warning says what to do.
func TestABucketWithAnOfflinePeerAfterTheBudgetHasOneCopyAndAWarning(t *testing.T) {
	fastWait(t)
	jsready.Budget = 60 * time.Millisecond
	oneCopyWorks = true
	t.Cleanup(func() { oneCopyWorks = false })
	js, seen := fakeCreate(t, 10005)
	var buf bytes.Buffer
	if _, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil))); err != nil {
		t.Fatal(err)
	}
	if n := len(*seen); n < 3 || (*seen)[n-1] != 1 {
		t.Fatalf("tries at 3, then one at 1: %v", *seen)
	}
	for _, want := range []string{"KV_B", "1 copy", "CB_AUTH_JS_REPLICAS", "restart", "all nodes", "$JS.API.STREAM.UPDATE.KV_B", "section 8.3"} {
		if !strings.Contains(buf.String(), want) {
			t.Errorf("the warning lacks %q:\n%s", want, buf.String())
		}
	}
}

// The caller's context ends in the pause after a 10005: that is no spent budget; the context's
// error returns, with no false "1 copy" warning and no request on the ended context.
func TestABucketWhoseContextEndsInAPauseHasNoOneCopyFallback(t *testing.T) {
	fastWait(t)
	jsready.First, jsready.Max = 2*time.Second, 2*time.Second
	js, seen := fakeCreate(t, 10005)
	var buf bytes.Buffer
	ctx, cancel := context.WithTimeout(context.Background(), 400*time.Millisecond)
	defer cancel()
	_, err := Create(ctx, js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil)))
	if !errors.Is(err, context.DeadlineExceeded) || strings.Contains(buf.String(), "1 copy") || len(*seen) != 1 {
		t.Fatalf("err %v, tries %v, log:\n%s", err, *seen, buf.String())
	}
}

// The "1 copy" warnings are logged after the creation with 1 worked, not before: a bucket that
// was not made gets none.
func TestNoOneCopyWarningForABucketThatWasNotMade(t *testing.T) {
	fastWait(t)
	jsready.Budget = 60 * time.Millisecond
	js, _ := fakeCreate(t, 10005) // the one-copy creation is refused too
	var buf bytes.Buffer
	if _, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil))); err == nil {
		t.Fatal("no error")
	}
	if strings.Contains(buf.String(), "1 copy") {
		t.Fatalf("a warning for a bucket that was not made:\n%s", buf.String())
	}
	js, _ = fakeCreate(t, 10074, 10074) // refused at the count, refused at 1
	buf.Reset()
	if _, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, slog.New(slog.NewTextHandler(&buf, nil))); err == nil {
		t.Fatal("no error")
	}
	if strings.Contains(buf.String(), "made with 1") {
		t.Fatalf("a warning for a bucket that was not made:\n%s", buf.String())
	}
}

// The error after the caller's context ended carries the last JetStream answer too.
func TestAContextEndKeepsTheLastAnswerOfABucket(t *testing.T) {
	fastWait(t)
	jsready.First, jsready.Max = 2*time.Second, 2*time.Second
	js, _ := fakeCreate(t, 10005)
	ctx, cancel := context.WithTimeout(context.Background(), 400*time.Millisecond)
	defer cancel()
	_, err := Create(ctx, js, jetstream.KeyValueConfig{Bucket: "B"}, 3, nil)
	var api *jetstream.APIError
	if !errors.Is(err, context.DeadlineExceeded) || !errors.As(err, &api) || api.ErrorCode != 10005 {
		t.Fatalf("err %v: want the context's error and the 10005 answer", err)
	}
}

// A creation with 1 copy that fails keeps the error of the first try in the message: with the
// refusal at the count, and with the budget spent on an offline peer.
func TestAFailedOneCopyCreationKeepsTheFirstError(t *testing.T) {
	fastWait(t)
	oneCopyAnswer = 10122
	t.Cleanup(func() { oneCopyAnswer = 0 })
	js, _ := fakeCreate(t, 10074) // refused at the count
	_, err := Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, nil)
	if err == nil || !strings.Contains(err.Error(), "10074") || !strings.Contains(err.Error(), "10122") {
		t.Fatalf("refused at the count: %v", err)
	}
	jsready.Budget = 60 * time.Millisecond
	js, _ = fakeCreate(t, 10005) // a peer that is offline
	_, err = Create(context.Background(), js, jetstream.KeyValueConfig{Bucket: "B"}, 3, nil)
	if err == nil || !strings.Contains(err.Error(), "10005") || !strings.Contains(err.Error(), "10122") {
		t.Fatalf("offline peer: %v", err)
	}
	var api *jetstream.APIError
	if !errors.As(err, &api) || api.ErrorCode != 10122 {
		t.Fatalf("%v: the later error stays the one to match", err)
	}
}

package consumers

import (
	"context"
	"encoding/json"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// RT-6.45 (#1253): the replica count of the streams and buckets.

// fakeJS answers STREAM.INFO and STREAM.UPDATE of a server without JetStream:
// a stream it has a config for is there, an update is recorded and kept, unless
// the stream is in refuse (an API error) or silent (no answer, a missing right).
type fakeJS struct {
	mu      sync.Mutex
	cfg     map[string]map[string]any
	updates map[string][]map[string]any
	refuse  map[string]bool
	silent  map[string]bool
}

func newFakeJS(t *testing.T, replicas map[string]int) (*fakeJS, *nats.Conn) {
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
	f := &fakeJS{cfg: map[string]map[string]any{}, updates: map[string][]map[string]any{}, refuse: map[string]bool{}, silent: map[string]bool{}}
	for name, n := range replicas {
		f.cfg[name] = map[string]any{"name": name, "subjects": []any{name + ".>"}, "storage": "file",
			"max_age": float64(31536000000000000), "max_bytes": float64(1 << 30), "num_replicas": float64(n), "deny_delete": true}
	}
	answer := func(m *nats.Msg, v any) {
		b, _ := json.Marshal(v)
		_ = m.Respond(b)
	}
	if _, err := nc.Subscribe("$JS.API.STREAM.INFO.*", func(m *nats.Msg) {
		name := m.Subject[strings.LastIndex(m.Subject, ".")+1:]
		f.mu.Lock()
		defer f.mu.Unlock()
		if c, ok := f.cfg[name]; ok {
			answer(m, map[string]any{"config": c})
			return
		}
		answer(m, map[string]any{"error": map[string]any{"code": 404, "err_code": errStreamNotFound, "description": "stream not found"}})
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := nc.Subscribe("$JS.API.STREAM.UPDATE.*", func(m *nats.Msg) {
		name := m.Subject[strings.LastIndex(m.Subject, ".")+1:]
		f.mu.Lock()
		defer f.mu.Unlock()
		var c map[string]any
		_ = json.Unmarshal(m.Data, &c)
		f.updates[name] = append(f.updates[name], c)
		switch {
		case f.silent[name]:
		case f.refuse[name]:
			answer(m, map[string]any{"error": map[string]any{"code": 500, "err_code": 10074, "description": "insufficient resources"}})
		default:
			f.cfg[name] = c
			answer(m, map[string]any{"config": c})
		}
	}); err != nil {
		t.Fatal(err)
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	return f, nc
}

func replicaManager(t *testing.T, nc *nats.Conn, rec *logRecorder, replicas int) *Manager {
	t.Helper()
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(rec), Replicas: replicas})
	if err != nil {
		t.Fatal(err)
	}
	return m
}

var twoStreams = []string{"BUS", "KV_BUS_DIRECTORY"}

func TestReplicasUnsetLeavesAnExistingStreamAlone(t *testing.T) {
	f, nc := newFakeJS(t, map[string]int{"BUS": 1, "KV_BUS_DIRECTORY": 3})
	rec := &logRecorder{}
	replicaManager(t, nc, rec, 0).EnsureReplicas(tctx(t), twoStreams)
	if len(f.updates) != 0 || len(rec.msgs) != 0 {
		t.Fatalf("unset: updates %v, log %v", f.updates, rec.msgs)
	}
}

func TestReplicasAcceptedAndRefused(t *testing.T) {
	_, nc := newFakeJS(t, nil)
	for _, n := range []int{0, 1, 3, 5} {
		if _, err := New(nc, Config{Bus: "bus", Presence: "presence", Replicas: n}); err != nil {
			t.Errorf("%d: %v", n, err)
		}
	}
	for _, n := range []int{2, 4, 6, -1} {
		if _, err := New(nc, Config{Bus: "bus", Presence: "presence", Replicas: n}); err == nil {
			t.Errorf("%d accepted", n)
		}
	}
	for n, want := range map[int]bool{0: false, 1: true, 2: false, 3: true, 4: false, 5: true, 7: false, -1: false} {
		if ValidReplicas(n) != want {
			t.Errorf("ValidReplicas(%d) is not %v", n, want)
		}
	}
}

// One update per stream that differs, with the whole configuration and only
// num_replicas changed; a stream that has the count already gets none.
func TestReplicasUpdateChangesOnlyTheCount(t *testing.T) {
	f, nc := newFakeJS(t, map[string]int{"BUS": 1, "KV_BUS_DIRECTORY": 3})
	before := map[string]any{}
	for k, v := range f.cfg["BUS"] {
		before[k] = v
	}
	rec := &logRecorder{}
	m := replicaManager(t, nc, rec, 3)
	m.EnsureReplicas(tctx(t), twoStreams)
	m.EnsureReplicas(tctx(t), twoStreams) // idempotent
	if len(f.updates["BUS"]) != 1 || len(f.updates["KV_BUS_DIRECTORY"]) != 0 {
		t.Fatalf("updates: %v", f.updates)
	}
	got := f.updates["BUS"][0]
	if got["num_replicas"] != float64(3) {
		t.Fatalf("num_replicas: %v", got["num_replicas"])
	}
	for k, v := range before {
		if k != "num_replicas" && !jsonEqual(got[k], v) {
			t.Errorf("%s changed: %v -> %v", k, v, got[k])
		}
	}
	if len(got) != len(before) {
		t.Errorf("keys differ: %v", got)
	}
	// Brought down again by an explicit 1.
	replicaManager(t, nc, rec, 1).EnsureReplicas(tctx(t), twoStreams)
	if len(f.updates["BUS"]) != 2 || f.updates["BUS"][1]["num_replicas"] != float64(1) {
		t.Fatalf("to 1: %v", f.updates["BUS"])
	}
}

func jsonEqual(a, b any) bool {
	x, _ := json.Marshal(a)
	y, _ := json.Marshal(b)
	return string(x) == string(y)
}

// A refusal or no answer only warns, naming the stream and the right; the
// next stream is still handled; a stream that is not there is skipped.
func TestReplicasRefusalAndTimeoutOnlyWarn(t *testing.T) {
	old := replicasWait
	replicasWait = 300 * time.Millisecond
	t.Cleanup(func() { replicasWait = old })
	f, nc := newFakeJS(t, map[string]int{"BUS": 1, "PRESENCE": 1, "STATS": 1})
	f.refuse["BUS"] = true
	f.silent["PRESENCE"] = true
	rec := &logRecorder{}
	var attrs []string
	m := replicaManager(t, nc, rec, 3)
	m.log = slog.New(&attrRecorder{logRecorder: rec, attrs: &attrs})
	m.EnsureReplicas(tctx(t), []string{"BUS", "PRESENCE", "GONE", "STATS"})
	if rec.count("WARN consumers: replica count of a stream not changed") != 2 {
		t.Fatalf("want two warnings: %v", rec.msgs)
	}
	all := strings.Join(attrs, " ")
	for _, want := range []string{"$JS.API.STREAM.UPDATE.BUS", "$JS.API.STREAM.UPDATE.PRESENCE", "stream=BUS", "stream=PRESENCE"} {
		if !strings.Contains(all, want) {
			t.Errorf("no %q in %s", want, all)
		}
	}
	if len(f.updates["STATS"]) != 1 || f.cfg["STATS"]["num_replicas"] != float64(3) {
		t.Fatalf("STATS after the failures: %v", f.updates["STATS"])
	}
}

// attrRecorder also keeps every record's attributes as key=value.
type attrRecorder struct {
	*logRecorder
	attrs *[]string
}

func (a *attrRecorder) Handle(ctx context.Context, rec slog.Record) error {
	rec.Attrs(func(at slog.Attr) bool {
		*a.attrs = append(*a.attrs, at.Key+"="+at.Value.String())
		return true
	})
	return a.logRecorder.Handle(ctx, rec)
}

// A server that refuses the count at creation (a single server) gets the
// stream with 1 and a warning; checkStream passes for a stream with another count.
func TestCreationRefusedAtThreeFallsBackToOne(t *testing.T) {
	admin, _ := statsLab(t)
	rec := &logRecorder{}
	m, err := New(admin, Config{Bus: "bus", Presence: "presence", Log: slog.New(rec), Replicas: 3})
	if err != nil {
		t.Fatal(err)
	}
	if err := m.EnsureCoreStreams(tctx(t)); err != nil {
		t.Fatal(err)
	}
	if got := statsConfig(t, m)["num_replicas"]; got != float64(1) {
		t.Fatalf("num_replicas: %v", got)
	}
	if rec.count("WARN consumers: replicas refused at creation") != 3 {
		t.Fatalf("want a warning per stream: %v", rec.msgs)
	}
	// An explicit 1 and an unset count make no warning.
	rec2 := &logRecorder{}
	for _, n := range []int{0, 1} {
		m2, _ := New(admin, Config{Bus: "bus2", Presence: "presence2", Log: slog.New(rec2), Replicas: n})
		_ = m2.EnsureCoreStreams(tctx(t))
	}
	if rec2.count("replicas refused") != 0 {
		t.Fatalf("no warning: %v", rec2.msgs)
	}
}

func TestACreationRequestTakesTheCount(t *testing.T) {
	var c map[string]any
	if err := json.Unmarshal([]byte(withReplicas(StatsStreamJSON("stats", 0), 5)), &c); err != nil || c["num_replicas"] != float64(5) {
		t.Fatalf("%v %v", c["num_replicas"], err)
	}
	if withReplicas(StatsStreamJSON("stats", 0), 0) != StatsStreamJSON("stats", 0) {
		t.Fatal("0 changes the request")
	}
	var st map[string]any
	_ = json.Unmarshal([]byte(withReplicas(StatsStreamJSON("stats", 0), 3)), &st)
	if err := checkStream(StatsStream, "stats.>", st); err != nil {
		t.Fatalf("checkStream with 3 replicas: %v", err)
	}
}

// The step ends with one line: how many streams it got to and how many are not at the count (below it, or above it
// when the lowering was refused)
// (also when its time ran out).
func TestReplicaCheckEndsWithOneSummaryLine(t *testing.T) {
	names := []string{"BUS", "KV_BUS_DIRECTORY", "PRESENCE"}
	t.Run("all fine", func(t *testing.T) {
		_, nc := newFakeJS(t, map[string]int{"BUS": 1, "KV_BUS_DIRECTORY": 3, "PRESENCE": 3})
		rec := &logRecorder{}
		replicaManager(t, nc, rec, 3).EnsureReplicas(tctx(t), names)
		if rec.count("3 of 3 checked, 0 not at the count") != 1 {
			t.Fatalf("%v", rec.msgs)
		}
	})
	t.Run("one stays below", func(t *testing.T) {
		f, nc := newFakeJS(t, map[string]int{"BUS": 1, "KV_BUS_DIRECTORY": 3, "PRESENCE": 3})
		f.refuse["BUS"] = true
		rec := &logRecorder{}
		replicaManager(t, nc, rec, 3).EnsureReplicas(tctx(t), names)
		if rec.count("3 of 3 checked, 1 not at the count") != 1 {
			t.Fatalf("%v", rec.msgs)
		}
	})
	t.Run("time ran out", func(t *testing.T) {
		_, nc := newFakeJS(t, map[string]int{"BUS": 1, "KV_BUS_DIRECTORY": 3, "PRESENCE": 3})
		rec := &logRecorder{}
		ctx, cancel := context.WithCancel(context.Background())
		cancel()
		replicaManager(t, nc, rec, 3).EnsureReplicas(ctx, names)
		if rec.count("0 of 3 checked, 0 not at the count") != 1 {
			t.Fatalf("%v", rec.msgs)
		}
	})
}

// A refused LOWERING (3 to 1) is a stream that is not at the count: the line says so at Warn and
// never reports "0 below the count" for it.
func TestARefusedLoweringIsReportedAsNotAtTheCount(t *testing.T) {
	f, nc := newFakeJS(t, map[string]int{"BUS": 3, "PRESENCE": 3})
	f.refuse["BUS"] = true
	rec := &logRecorder{}
	replicaManager(t, nc, rec, 1).EnsureReplicas(tctx(t), []string{"BUS", "PRESENCE"})
	if rec.count("WARN consumers: replica check: 2 of 2 checked, 1 not at the count") != 1 || rec.count("below the count") != 0 {
		t.Fatalf("%v", rec.msgs)
	}
	if rec.count("INFO consumers: replica check") != 0 {
		t.Fatalf("an Info line although a lowering was refused: %v", rec.msgs)
	}
}

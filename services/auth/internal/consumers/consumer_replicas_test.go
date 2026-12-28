package consumers

import (
	"encoding/json"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/jsready"
)

// RT-6.45 (#1253, part 2): the in-memory consumers follow the replica count
// when it is set above 1, and a start in a cluster that is still starting waits.

func TestConsumerReplicasOnlyWhenSetAboveOne(t *testing.T) {
	for n, want := range map[int]int{0: 0, 1: 0, 3: 3, 5: 5} {
		m := &Manager{cfg: Config{Replicas: n}}
		c := &nats.ConsumerConfig{Durable: "x", MemoryStorage: true}
		if got := m.consumerReplicas(c).Replicas; got != want {
			t.Errorf("setting %d: consumer replicas %d, want %d", n, got, want)
		}
	}
}

func TestTheSameChecksSeeADifferingReplicaCountOnlyWhenSet(t *testing.T) {
	base := nats.ConsumerConfig{Durable: "x", DeliverSubject: "d", AckPolicy: nats.AckNonePolicy,
		DeliverPolicy: nats.DeliverLastPerSubjectPolicy, FilterSubject: "f", MemoryStorage: true,
		InactiveThreshold: time.Minute}
	r := func(n int) nats.ConsumerConfig { c := base; c.Replicas = n; return c }
	for name, same := range map[string]func(have, want nats.ConsumerConfig) bool{
		"person": samePerson, "metrics": sameMetricsConsumer,
	} {
		if same(r(0), r(3)) {
			t.Errorf("%s: a consumer made without a count is the same as one wanted at 3", name)
		}
		if same(r(1), r(3)) {
			t.Errorf("%s: 1 is the same as 3", name)
		}
		if !same(r(3), r(3)) {
			t.Errorf("%s: 3 is not the same as 3", name)
		}
		// unset (want 0): whatever the existing consumer has, it is kept
		for _, have := range []int{0, 1, 3} {
			if !same(r(have), r(0)) {
				t.Errorf("%s: unset recreates a consumer with %d", name, have)
			}
		}
	}
}

// A server that cannot give a consumer the count (a stream of one node, the
// operator not done raising it) must not fail the logins: the consumer is
// made without it, once, with a warning, and the next ones are asked without.
func TestAConsumerTheServerRefusesAtThreeIsMadeWithoutTheCount(t *testing.T) {
	admin, _ := statsLab(t)
	rec := &logRecorder{}
	m, err := New(admin, Config{Bus: "bus", Presence: "presence", Stats: "stats", Log: slog.New(rec), Replicas: 3})
	if err != nil {
		t.Fatal(err)
	}
	if err := m.EnsureCoreStreams(tctx(t)); err != nil { // refused at 3: made with 1
		t.Fatal(err)
	}
	if err := m.EnsureMetrics(tctx(t)); err != nil {
		t.Fatalf("EnsureMetrics: %v", err)
	}
	if rec.count("WARN consumers: replicas refused for a consumer") != 1 {
		t.Fatalf("one warning: %v", rec.msgs)
	}
	js, _ := admin.JetStream()
	ci, err := js.ConsumerInfo(PresenceStream, MetricsPresenceName)
	if err != nil || ci.Config.Replicas > 1 {
		t.Fatalf("consumer %v err %v", ci, err)
	}
	// and the next ensure keeps it, no remake, no second warning
	if err := m.EnsureMetrics(tctx(t)); err != nil || rec.count("replicas refused for a consumer") != 1 || rec.count("made anew") != 0 {
		t.Fatalf("second ensure: %v %v", err, rec.msgs)
	}
}

// scripted answers STREAM.INFO (not found) and STREAM.CREATE of a server that
// is still starting: the first `busy` creations get 10008, then `then`.
type scripted struct {
	mu      sync.Mutex
	creates []string // each create request's num_replicas
}

func scriptedServer(t *testing.T, busy int, then map[string]any) (*Manager, *scripted, *logRecorder) {
	t.Helper()
	_, nc := newFakeJS(t, nil)
	s := &scripted{}
	if _, err := nc.Subscribe("$JS.API.STREAM.CREATE.*", func(m *nats.Msg) {
		var c map[string]any
		_ = json.Unmarshal(m.Data, &c)
		s.mu.Lock()
		defer s.mu.Unlock()
		s.creates = append(s.creates, jsonNum(c["num_replicas"]))
		var out any = then
		if len(s.creates) <= busy {
			out = map[string]any{"error": map[string]any{"code": 503, "err_code": 10008, "description": "JetStream system temporarily unavailable"}}
		}
		b, _ := json.Marshal(out)
		_ = m.Respond(b)
	}); err != nil {
		t.Fatal(err)
	}
	rec := &logRecorder{}
	m := replicaManager(t, nc, rec, 3)
	b, f, mx := jsready.Budget, jsready.First, jsready.Max
	jsready.Budget, jsready.First, jsready.Max = 2*time.Second, time.Millisecond, 4*time.Millisecond
	t.Cleanup(func() { jsready.Budget, jsready.First, jsready.Max = b, f, mx })
	return m, s, rec
}

func jsonNum(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}

func TestACreationWaitsForAClusterThatIsStarting(t *testing.T) {
	m, s, rec := scriptedServer(t, 3, map[string]any{"config": map[string]any{}})
	if err := m.create(tctx(t), "BUS", BusStreamJSON("bus", 0)); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(s.creates, ","); got != "3,3,3,3" {
		t.Fatalf("every try asks for 3 and none falls back to 1: %s", got)
	}
	if rec.count("WARN JetStream is not ready yet") != 3 || rec.count("replicas refused") != 0 {
		t.Fatalf("one line per failed attempt, no fallback: %v", rec.msgs)
	}
	for _, r := range rec.msgs {
		if strings.Contains(r, "not ready yet") && !strings.Contains(r, "10008") {
			t.Errorf("the line names the cause: %q", r)
		}
	}
}

func TestACreationThatIsNeverReadyFailsWithTheClearError(t *testing.T) {
	m, s, _ := scriptedServer(t, 1<<20, nil)
	jsready.Budget = 50 * time.Millisecond
	err := m.create(tctx(t), "BUS", BusStreamJSON("bus", 0))
	if err == nil || !strings.Contains(err.Error(), "still not ready") || !strings.Contains(err.Error(), "10008") {
		t.Fatalf("err %v", err)
	}
	if len(s.creates) < 2 {
		t.Fatalf("tried %d times", len(s.creates))
	}
}

// Other answers keep part 1's way: refused at 3 is made with 1 at once; not clustered (10074) too.
func TestOtherAnswersDoNotWaitAndStillFallBackToOne(t *testing.T) {
	_, nc := newFakeJS(t, nil)
	var mu sync.Mutex
	var seen []string
	if _, err := nc.Subscribe("$JS.API.STREAM.CREATE.*", func(msg *nats.Msg) {
		var c map[string]any
		_ = json.Unmarshal(msg.Data, &c)
		mu.Lock()
		defer mu.Unlock()
		seen = append(seen, jsonNum(c["num_replicas"]))
		out := map[string]any{"config": map[string]any{}}
		if n, _ := c["num_replicas"].(float64); n > 1 {
			out = map[string]any{"error": map[string]any{"code": 500, "err_code": 10074, "description": "replicas > 1 not supported in non-clustered mode"}}
		}
		b, _ := json.Marshal(out)
		_ = msg.Respond(b)
	}); err != nil {
		t.Fatal(err)
	}
	rec2 := &logRecorder{}
	m2 := replicaManager(t, nc, rec2, 3)
	if err := m2.create(tctx(t), "BUS", BusStreamJSON("bus", 0)); err != nil {
		t.Fatal(err)
	}
	if strings.Join(seen, ",") != "3,1" || rec2.count("WARN consumers: replicas refused at creation") != 1 || rec2.count("not ready yet") != 0 {
		t.Fatalf("%v %v", seen, rec2.msgs)
	}
}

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

	"github.com/dembaca/choirbus/services/auth/internal/jsready"
)

// RT-6.45 (#1253): a start with CB_AUTH_JS_REPLICAS above 1 waits for a
// cluster without a meta leader (no answer at all) and for a peer that is
// still offline (10005), inside the jsready budget.

const codeSilent = -1

// scriptedStream answers STREAM.INFO.BUS and STREAM.CREATE.BUS from scripts of
// err_codes (0 success, codeSilent no answer, the last one repeating).
type scriptedStream struct {
	mu      sync.Mutex
	info    []int
	create  []int
	made    []byte
	infos   int
	creates []int // num_replicas of every creation request
	offline bool  // a creation with more than one copy is answered 10005
}

func scriptedJS(t *testing.T, info, create []int) (*scriptedStream, *nats.Conn) {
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
	f := &scriptedStream{info: info, create: create}
	reply := func(m *nats.Msg, code int, ok any) {
		switch code {
		case codeSilent:
			return
		case 0:
			b, _ := json.Marshal(ok)
			_ = m.Respond(b)
		default:
			b, _ := json.Marshal(map[string]any{"error": map[string]any{"code": 400, "err_code": code, "description": "scripted"}})
			_ = m.Respond(b)
		}
	}
	if _, err := nc.Subscribe("$JS.API.STREAM.INFO.BUS", func(m *nats.Msg) {
		f.mu.Lock()
		defer f.mu.Unlock()
		f.infos++
		if f.made == nil {
			if code := f.info[min(f.infos-1, len(f.info)-1)]; code != 0 {
				reply(m, code, nil)
				return
			}
			reply(m, errStreamNotFound, nil)
			return
		}
		reply(m, 0, map[string]any{"config": json.RawMessage(f.made)})
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := nc.Subscribe("$JS.API.STREAM.CREATE.BUS", func(m *nats.Msg) {
		f.mu.Lock()
		defer f.mu.Unlock()
		var c struct {
			Replicas int `json:"num_replicas"`
		}
		_ = json.Unmarshal(m.Data, &c)
		code := f.create[min(len(f.creates), len(f.create)-1)]
		if f.offline && c.Replicas > 1 {
			code = 10005
		}
		f.creates = append(f.creates, c.Replicas)
		if code == 0 {
			f.made = append([]byte(nil), m.Data...)
		}
		reply(m, code, map[string]any{"config": json.RawMessage(m.Data)})
	}); err != nil {
		t.Fatal(err)
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	return f, nc
}

func waitSettings(t *testing.T, budget time.Duration) {
	t.Helper()
	b, f, mx, a := jsready.Budget, jsready.First, jsready.Max, jsready.Attempt
	jsready.Budget, jsready.First, jsready.Max, jsready.Attempt = budget, time.Millisecond, 4*time.Millisecond, 100*time.Millisecond
	t.Cleanup(func() { jsready.Budget, jsready.First, jsready.Max, jsready.Attempt = b, f, mx, a })
}

func ensureBus(m *Manager, ctx context.Context) error {
	return m.ensure(ctx, BusStream, BusStreamJSON("bus", 0), "bus.>")
}

func timed(t *testing.T, d time.Duration) context.Context {
	t.Helper()
	c, cancel := context.WithTimeout(context.Background(), d)
	t.Cleanup(cancel)
	return c
}

// Finding 1: no answer before a meta leader is not ready yet, not a failure.
func TestNoAnswerWaitsInAClusterStart(t *testing.T) {
	waitSettings(t, time.Minute)
	f, nc := scriptedJS(t, []int{codeSilent, codeSilent, 0}, []int{codeSilent, 0})
	rec := &logRecorder{}
	m := replicaManager(t, nc, rec, 3)
	if err := ensureBus(m, timed(t, 10*time.Second)); err != nil {
		t.Fatalf("%v; log %v", err, rec.msgs)
	}
	if len(f.creates) != 2 || f.creates[0] != 3 || f.creates[1] != 3 {
		t.Fatalf("creations: %v", f.creates)
	}
	if rec.count("JetStream is not ready yet") != 3 {
		t.Fatalf("one line per attempt (2 infos + 1 create): %v", rec.msgs)
	}
}

// Without the setting (or at 1) a request that is not answered is one try, as before.
func TestNoAnswerIsOneTryWithoutTheSetting(t *testing.T) {
	waitSettings(t, time.Minute)
	for _, n := range []int{0, 1} {
		f, nc := scriptedJS(t, []int{codeSilent}, []int{0})
		m := replicaManager(t, nc, &logRecorder{}, n)
		if err := ensureBus(m, timed(t, 600*time.Millisecond)); err == nil {
			t.Fatalf("%d: no error", n)
		}
		if f.infos != 1 {
			t.Fatalf("%d: %d requests, want 1", n, f.infos)
		}
	}
}

// Finding 2: a peer that is offline (10005) is waited for, every try at 3.
func TestOfflinePeerIsWaitedFor(t *testing.T) {
	waitSettings(t, time.Minute)
	f, nc := scriptedJS(t, []int{errStreamNotFound}, []int{10005, 10005, 0})
	rec := &logRecorder{}
	m := replicaManager(t, nc, rec, 3)
	if err := ensureBus(m, timed(t, 10*time.Second)); err != nil {
		t.Fatalf("%v; log %v", err, rec.msgs)
	}
	if len(f.creates) != 3 || f.creates[0] != 3 || f.creates[2] != 3 || rec.count("refused") != 0 {
		t.Fatalf("creations %v, log %v", f.creates, rec.msgs)
	}
}

// When the budget runs out: one copy as today, and a warning that says what to do.
func TestOfflinePeerAfterTheBudgetMakesOneCopyAndSaysWhatToDo(t *testing.T) {
	waitSettings(t, 60*time.Millisecond)
	f, nc := scriptedJS(t, []int{errStreamNotFound}, []int{0})
	f.offline = true
	rec := &logRecorder{}
	var attrs []string
	m := replicaManager(t, nc, rec, 3)
	m.log = slog.New(&attrRecorder{logRecorder: rec, attrs: &attrs})
	if err := ensureBus(m, timed(t, 10*time.Second)); err != nil {
		t.Fatalf("%v; log %v", err, rec.msgs)
	}
	n := len(f.creates)
	if n < 3 || f.creates[n-1] != 1 || f.creates[n-2] != 3 {
		t.Fatalf("tries at 3, then one at 1: %v", f.creates)
	}
	if rec.count("not ready yet") < 1 {
		t.Fatalf("a line per wait: %v", rec.msgs)
	}
	all := strings.Join(rec.msgs, " ") + " " + strings.Join(attrs, " ")
	for _, want := range []string{"BUS", "1 copy", "CB_AUTH_JS_REPLICAS", "restart", "all nodes", "$JS.API.STREAM.UPDATE.BUS", "section 8.3"} {
		if !strings.Contains(all, want) {
			t.Errorf("the warning lacks %q: %s", want, all)
		}
	}
}

// A refusal with another answer (a single server) is still no wait.
func TestOtherRefusalFallsBackAtOnce(t *testing.T) {
	waitSettings(t, time.Minute)
	f, nc := scriptedJS(t, []int{errStreamNotFound}, []int{10074, 0})
	if err := ensureBus(replicaManager(t, nc, &logRecorder{}, 3), timed(t, 10*time.Second)); err != nil {
		t.Fatal(err)
	}
	if len(f.creates) != 2 || f.creates[1] != 1 {
		t.Fatalf("%v", f.creates)
	}
}

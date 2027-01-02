package consumers

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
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

// snapshot reads the counters the handlers write, under their lock.
func (f *scriptedStream) snapshot() (infos int, creates []int) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.infos, append([]int(nil), f.creates...)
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
	if _, creates := f.snapshot(); len(creates) != 2 || creates[0] != 3 || creates[1] != 3 {
		t.Fatalf("creations: %v", creates)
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
		if infos, _ := f.snapshot(); infos != 1 {
			t.Fatalf("%d: %d requests, want 1", n, infos)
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
	if _, creates := f.snapshot(); len(creates) != 3 || creates[0] != 3 || creates[2] != 3 || rec.count("refused") != 0 {
		t.Fatalf("creations %v, log %v", creates, rec.msgs)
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
	_, creates := f.snapshot()
	n := len(creates)
	if n < 3 || creates[n-1] != 1 || creates[n-2] != 3 {
		t.Fatalf("tries at 3, then one at 1: %v", creates)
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
	if _, creates := f.snapshot(); len(creates) != 2 || creates[1] != 1 {
		t.Fatalf("%v", creates)
	}
}

// The caller's context ends in the pause after a 10005: that is no spent budget. No false
// "created with 1 copy" warning, no request on an ended context; the context's error returns.
func TestAContextEndAfterAnOfflinePeerIsNoOneCopyFallback(t *testing.T) {
	waitSettings(t, time.Minute)
	jsready.First, jsready.Max = 2*time.Second, 2*time.Second // a long pause
	f, nc := scriptedJS(t, []int{errStreamNotFound}, []int{0})
	f.offline = true
	rec := &logRecorder{}
	m := replicaManager(t, nc, rec, 3)
	err := ensureBus(m, timed(t, 400*time.Millisecond))
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err %v, want the context's", err)
	}
	if rec.count("1 copy") != 0 {
		t.Fatalf("a false warning: %v", rec.msgs)
	}
	if _, creates := f.snapshot(); len(creates) != 1 {
		t.Fatalf("creations %v, want the one try before the pause", creates)
	}
}

// When the caller's time ended after a 10005, the error that returns carries the context's error
// and the last JetStream answer, so the log does not blame missing rights.
func TestAContextEndKeepsTheLastJetStreamAnswer(t *testing.T) {
	waitSettings(t, time.Minute)
	jsready.First, jsready.Max = 2*time.Second, 2*time.Second
	f, nc := scriptedJS(t, []int{errStreamNotFound}, []int{0})
	f.offline = true
	err := ensureBus(replicaManager(t, nc, &logRecorder{}, 3), timed(t, 400*time.Millisecond))
	var api *apiError
	if !errors.Is(err, context.DeadlineExceeded) || !errors.As(err, &api) || api.ErrCode != 10005 {
		t.Fatalf("err %v: want the context's error and the 10005 answer", err)
	}
	if strings.Contains(streamErr("BUS", err).Error(), "needs publish") {
		t.Fatalf("the log blames the rights for a peer that is offline: %v", streamErr("BUS", err))
	}
}

// The "created with 1 copy" warning is logged after the creation worked, so it is true when read.
func TestTheOneCopyWarningComesAfterTheCreationWorked(t *testing.T) {
	waitSettings(t, 60*time.Millisecond)
	f, nc := scriptedJS(t, []int{errStreamNotFound}, []int{10074}) // the one-copy creation fails too
	f.offline = true
	rec := &logRecorder{}
	if err := ensureBus(replicaManager(t, nc, rec, 3), timed(t, 10*time.Second)); err == nil {
		t.Fatal("no error")
	}
	if rec.count("1 copy") != 0 {
		t.Fatalf("a warning for a stream that was not made: %v", rec.msgs)
	}
	// a refusal at the count with another answer: the same
	_, nc2 := scriptedJS(t, []int{errStreamNotFound}, []int{10074, 10074})
	rec2 := &logRecorder{}
	if err := ensureBus(replicaManager(t, nc2, rec2, 3), timed(t, 10*time.Second)); err == nil {
		t.Fatal("no error")
	}
	if rec2.count("made with 1") != 0 {
		t.Fatalf("a warning for a stream that was not made: %v", rec2.msgs)
	}
	_, nc3 := scriptedJS(t, []int{errStreamNotFound}, []int{10074, 0})
	rec3 := &logRecorder{}
	if err := ensureBus(replicaManager(t, nc3, rec3, 3), timed(t, 10*time.Second)); err != nil || rec3.count("made with 1") != 1 {
		t.Fatalf("err %v, %v", err, rec3.msgs)
	}
}

// RT-6.45: a peer that is offline is no missing right: JetStream's answer comes first, as in
// streamErr; the bridge's resources blame the rights only for no answer at all.
func TestAnOfflinePeerIsNoMissingRightForTheBridgeResources(t *testing.T) {
	late := fmt.Errorf("%w; the last JetStream answer: %w", context.DeadlineExceeded, &apiError{Code: 500, ErrCode: 10005})
	if rightsMissing(late) {
		t.Fatalf("%v is an answer, no missing right", late)
	}
	if !rightsMissing(context.DeadlineExceeded) || !rightsMissing(nats.ErrNoResponders) {
		t.Fatal("no answer at all is the rights' sign")
	}
	if rightsMissing(&apiError{Code: 500, ErrCode: 10074}) || rightsMissing(nil) {
		t.Fatal("an answer, or none, is not")
	}
}

// When the create with one copy fails too (the bucket is not made, the stream is not made), the
// error of the first try stays in the message.
func TestAFailedOneCopyCreationKeepsTheFirstError(t *testing.T) {
	waitSettings(t, time.Minute)
	f, nc := scriptedJS(t, []int{errStreamNotFound}, []int{10074, 10122})
	_ = f
	err := ensureBus(replicaManager(t, nc, &logRecorder{}, 3), timed(t, 10*time.Second))
	if err == nil || !strings.Contains(err.Error(), "10074") || !strings.Contains(err.Error(), "10122") {
		t.Fatalf("err %v: want the refusal at the count and the failure with one copy", err)
	}
	var api *apiError
	if !errors.As(err, &api) || api.ErrCode != 10122 {
		t.Fatalf("err %v: the later error stays the one to match", err)
	}
}

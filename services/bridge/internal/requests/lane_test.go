package requests

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// The lane (RT-6.23 step 5): a document's get passes the workers' pool, holds one
// of a few slots until its last part is published, and is told busy in time.

// laneRig is a handler whose file requests go to a lane and block until the test
// lets them go; a header line runs on the pool.
type laneRig struct {
	nc      *nats.Conn
	ch      <-chan *nats.Msg
	started chan string // the agents whose piece began
	release chan struct{}
	once    sync.Once
}

func newLaneRig(t *testing.T, conf Lane) *laneRig {
	t.Helper()
	srv, nc := start(t)
	r := &laneRig{nc: nc, ch: watch(t, nc), started: make(chan string, 64), release: make(chan struct{})}
	conf.Takes = func(req Request) bool { return req.Kind == "file" }
	startHandler(t, srv, nc, &Handler{Log: quiet, Prefix: "req", Lane: &conf, Handlers: map[string]Piece{
		"file":   r.piece,
		"header": func(context.Context, string, Request) ([]Reply, error) { return parts(1), nil },
	}})
	t.Cleanup(r.free) // before the handler's own cleanup: the pieces must be able to return
	return r
}

func (r *laneRig) free() { r.once.Do(func() { close(r.release) }) }

func (r *laneRig) piece(ctx context.Context, agent string, _ Request) ([]Reply, error) {
	r.started <- agent
	select {
	case <-r.release:
		return parts(1), nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func parts(n int) []Reply {
	out := make([]Reply, n)
	for i := range out {
		out[i] = Reply{Result: json.RawMessage(`{}`)}
	}
	return out
}

// ask publishes the n-th request of its kind as agent.
func (r *laneRig) ask(t *testing.T, kind, agent string, n int) {
	t.Helper()
	publish(t, r.nc, "req."+kind+"."+agent, body(kind, fmt.Sprintf("%016d", n)))
}

// begun waits until the piece runs for one more agent.
func (r *laneRig) begun(t *testing.T) string {
	t.Helper()
	select {
	case agent := <-r.started:
		return agent
	case <-time.After(3 * time.Second):
		t.Fatal("no request of the lane began")
		return ""
	}
}

// errorOf is the next answer's error, with the subject's agent.
func errorOf(t *testing.T, ch <-chan *nats.Msg) (string, string) {
	t.Helper()
	m := want(t, ch, 3*time.Second)
	var a answer
	if err := json.Unmarshal(m.Data, &a); err != nil {
		t.Fatal(err)
	}
	return strings.Split(m.Subject, ".")[1], a.Error
}

// More documents than there are workers, all stuck: a header line is answered at once.
func TestAFullLaneLeavesTheWorkersFree(t *testing.T) {
	r := newLaneRig(t, Lane{Slots: 2, Wait: time.Minute, Deadline: time.Minute})
	for i := range workerCount + 2 {
		r.ask(t, "file", fmt.Sprintf("agent-%d", i), i)
	}
	r.begun(t)
	r.begun(t)
	r.ask(t, "header", "alice", 99)
	if agent, e := errorOf(t, r.ch); agent != "alice" || e != "" {
		t.Fatalf("the header line: %s %q", agent, e)
	}
	select {
	case agent := <-r.started:
		t.Fatalf("a third document began beside the two slots: %s", agent)
	case <-time.After(100 * time.Millisecond):
	}
}

// Without a free slot a request is told busy after the wait, not after the deadline.
func TestALaneWithoutAFreeSlotAnswersBusy(t *testing.T) {
	r := newLaneRig(t, Lane{Slots: 1, Wait: 50 * time.Millisecond, Deadline: time.Minute})
	r.ask(t, "file", "alice", 1)
	r.begun(t)
	r.ask(t, "file", "bob", 2)
	if agent, e := errorOf(t, r.ch); agent != "bob" || e != busyLane {
		t.Fatalf("%s got %q", agent, e)
	}
}

// One request per agent: its second is told busy at once, and its place is free
// again once the first is answered.
func TestAnAgentHasOnePlaceInTheLane(t *testing.T) {
	r := newLaneRig(t, Lane{Slots: 2, Wait: time.Minute, Deadline: time.Minute})
	r.ask(t, "file", "alice", 1)
	r.begun(t)
	r.ask(t, "file", "alice", 2)
	if _, e := errorOf(t, r.ch); e != busyOwn {
		t.Fatalf("the second got %q", e)
	}
	r.free()
	if _, e := errorOf(t, r.ch); e != "" {
		t.Fatalf("the first got %q", e)
	}
	time.Sleep(50 * time.Millisecond) // the place is given back after the answer
	r.ask(t, "file", "alice", 3)
	if _, e := errorOf(t, r.ch); e != "" {
		t.Fatalf("the third got %q", e)
	}
}

// The requests a lane holds are bounded, waiting ones included.
func TestTheLaneHoldsAFewRequestsOnly(t *testing.T) {
	r := newLaneRig(t, Lane{Slots: 1, Wait: time.Minute, Deadline: time.Minute})
	for i := range laneOpen + 1 {
		r.ask(t, "file", fmt.Sprintf("agent-%d", i), i)
	}
	if agent, e := errorOf(t, r.ch); agent != fmt.Sprintf("agent-%d", laneOpen) || e != busyLane {
		t.Fatalf("%s got %q", agent, e)
	}
}

// The deadline is the piece's context.
func TestTheLanesDeadlineEndsThePiece(t *testing.T) {
	r := newLaneRig(t, Lane{Slots: 1, Wait: time.Minute, Deadline: 50 * time.Millisecond})
	r.ask(t, "file", "alice", 1)
	if _, e := errorOf(t, r.ch); e != context.DeadlineExceeded.Error() {
		t.Fatalf("got %q", e)
	}
}

// A slot is free only once the last part is published: the bytes live until then.
func TestASlotIsHeldUntilTheLastPartIsOut(t *testing.T) {
	const many = 60
	srv, nc := start(t)
	ch := watch(t, nc)
	out := make(chan int, 2)
	startHandler(t, srv, nc, &Handler{Log: quiet, Prefix: "req",
		Lane: &Lane{Takes: func(Request) bool { return true }, Slots: 1, Wait: time.Minute, Deadline: time.Minute},
		Handlers: map[string]Piece{"file": func(context.Context, string, Request) ([]Reply, error) {
			out <- len(ch) // the parts published when a piece begins
			time.Sleep(50 * time.Millisecond)
			return parts(many), nil
		}}})
	publish(t, nc, "req.file.alice", body("file", fmt.Sprintf("%016d", 1)))
	publish(t, nc, "req.file.bob", body("file", fmt.Sprintf("%016d", 2)))
	if first, second := <-out, <-out; first != 0 || second != many {
		t.Fatalf("the second document began after %d of the first one's %d parts", second, many)
	}
}

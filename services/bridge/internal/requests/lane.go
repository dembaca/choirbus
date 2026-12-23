package requests

import (
	"context"
	"sync"
	"time"
)

// A Lane takes the requests that hold a lot of memory for long (a document's
// bytes, RT-6.23 step 5) off the workers' pool: each runs on a goroutine of its
// own, at most Slots at once, and holds its slot until its last part is
// published, since the answer's bytes live that long. The pool's workers never
// wait for a slot, so a queue of documents cannot starve a history read, an
// image or a header line.
type Lane struct {
	// Takes says whether a request goes here. It runs on the receive loop, so it
	// must be cheap, a large payload included.
	Takes func(Request) bool
	Slots int // the requests answered at once, over all agents
	// Wait is how long a request waits for a slot before it is told busy.
	Wait time.Duration
	// Deadline is the whole request's, the wait for its slot and the sending of
	// its parts included: the context of its piece ends then, and parts that
	// are not out by then stay unsent, also when NATS is gone.
	Deadline time.Duration
}

// laneOpen bounds the requests a lane holds, waiting ones included: one per
// agent, and at most this many agents.
const laneOpen = 16

// The lane's own refusals: the caller asks again.
const (
	busyLane = "busy: other documents are on their way, ask again"
	busyOwn  = "busy: another document of yours is on its way, ask again"
)

// lane is a Lane's state for one Run.
type lane struct {
	Lane
	slots chan struct{}
	done  sync.WaitGroup

	mu   sync.Mutex
	open map[string]bool // the agents with a request in the lane
}

// newLane is the state of conf, nil without one.
func newLane(conf *Lane) *lane {
	if conf == nil {
		return nil
	}
	return &lane{Lane: *conf, slots: make(chan struct{}, conf.Slots), open: map[string]bool{}}
}

// takes says whether the request goes to the lane; without a lane none does.
func (l *lane) takes(req Request) bool { return l != nil && l.Takes(req) }

// wait ends when every request of the lane is answered or given up.
func (l *lane) wait() {
	if l != nil {
		l.done.Wait()
	}
}

// enter books the agent's one place, or says why there is none.
func (l *lane) enter(agent string) string {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.open[agent] {
		return busyOwn
	}
	if len(l.open) >= laneOpen {
		return busyLane
	}
	l.open[agent] = true
	return ""
}

// leave gives the agent's place back.
func (l *lane) leave(agent string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	delete(l.open, agent)
}

// slot waits for one of the lane's slots; false when none freed up in time.
func (l *lane) slot(ctx context.Context) bool {
	t := time.NewTimer(l.Wait)
	defer t.Stop()
	select {
	case l.slots <- struct{}{}:
		return true
	case <-t.C:
		return false
	case <-ctx.Done():
		return false
	}
}

// detour answers one request in the lane, off the receive loop.
func (r *runner) detour(ctx context.Context, j job) {
	if why := r.lane.enter(j.agent); why != "" {
		r.busyJob(j.agent, busyTo(j.req, why))
		return
	}
	r.lane.done.Add(1)
	go func() {
		defer r.lane.done.Done()
		defer r.lane.leave(j.agent)
		r.laned(ctx, j)
	}()
}

// laned waits for a slot and answers; the slot is free again once the last part
// is published or given up, not when the piece returned it.
func (r *runner) laned(ctx context.Context, j job) {
	ctx, cancel := context.WithTimeout(ctx, r.lane.Deadline)
	defer cancel()
	if !r.lane.slot(ctx) {
		r.sendAnswer(ctx, j.agent, busyTo(j.req, busyLane))
		return
	}
	defer func() { <-r.lane.slots }()
	r.answer(ctx, j)
}

// busyTo is a validated request's one-part refusal.
func busyTo(req Request, why string) Answer {
	return Answer{V: 1, Request: req.Request, Kind: req.Kind, Part: 1, Last: true, Error: why}
}

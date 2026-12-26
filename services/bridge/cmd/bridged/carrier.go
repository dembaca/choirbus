package main

import (
	"context"
	"log/slog"
	"sync"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/reader"
)

// carrierRetry is how long a home's reader waits after it stopped on an error
// before it starts again.
const carrierRetry = time.Minute

// carrierRightsWait is how long a new home waits for the reconnect that brings
// its rights before it starts anyway (#1195): the renewer reconnects within
// renewDebounce of the change, so this only bounds a reconnect that failed.
const carrierRightsWait = 30 * time.Second

// carrier runs a reader and its filter check for each home the set carries
// (#318): a home that joins starts, one that leaves (halted, retired, its
// binding dropped) stops, with no restart of the bridge. A reader that stops
// on an error starts again after carrierRetry, or at once when the bridge
// connects again (a new home's rights come with the reconnect, RT-6.36 step 9);
// the other homes go on.
type carrier struct {
	set *homes.Set
	// pipeline builds a home's reader and filter check.
	pipeline func(home string) (*reader.Reader, *reader.FilterCheck)
	log      *slog.Logger
	stuck    func(bool) // health.stuckOn
	// unnoted clears a stopped home's "answers not noted" (health.answersMissing)
	unnoted func(home string, missing bool)
	retry   time.Duration
	// reconnected wakes a stopped home's reader at the bridge's next connect
	reconnected *reconnects
	// held says whether the bridge's credential holds a home's rights (the
	// renewer's holds); nil: every home's. A home not held waits for the next
	// connect, at most rightsWait, before its reader and filter check start.
	held       func(home string) bool
	rightsWait time.Duration

	mu      sync.Mutex
	running map[string]*carried
}

type carried struct {
	cancel context.CancelFunc
	done   chan struct{}
	mu     sync.Mutex
	stuck  bool // what this home last told the health counter
	reader *reader.Reader
}

// oldestUndelivered is the oldest waiting post's start across the carried homes;
// a home no longer carried takes its own with it.
func (c *carrier) oldestUndelivered() (oldest time.Time, waiting bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	for _, h := range c.running {
		at, ok := h.reader.Undelivered()
		if !ok {
			continue
		}
		if !waiting || at.Before(oldest) {
			oldest, waiting = at, true
		}
	}
	return oldest, waiting
}

// stuckOn reports a transition only, and once the home stops it reports
// nothing more.
func (c *carried) stuckOn(report func(bool), on bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.stuck == on {
		return
	}
	c.stuck = on
	if report != nil {
		report(on)
	}
}

// run follows the set until ctx ends, then stops every home and waits for it.
func (c *carrier) run(ctx context.Context, nc *nats.Conn) {
	watch := c.set.Watch()
	c.sync(ctx, nc)
	for {
		select {
		case <-ctx.Done():
			c.mu.Lock()
			for home, h := range c.running {
				c.stop(home, h)
			}
			c.mu.Unlock()
			return
		case <-watch:
			c.sync(ctx, nc)
		}
	}
}

func (c *carrier) sync(ctx context.Context, nc *nats.Conn) {
	want := c.set.List()
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.running == nil {
		c.running = map[string]*carried{}
	}
	keep := map[string]bool{}
	for _, home := range want {
		keep[home] = true
		if c.running[home] == nil {
			c.running[home] = c.start(ctx, nc, home)
		}
	}
	for home, h := range c.running {
		if !keep[home] {
			c.stop(home, h)
		}
	}
}

func (c *carrier) stop(home string, h *carried) {
	h.cancel()
	<-h.done
	h.stuckOn(c.stuck, false)
	if c.unnoted != nil {
		c.unnoted(home, false)
	}
	delete(c.running, home)
	c.log.Info("bridge: a home is no longer read", "home", home)
}

func (c *carrier) start(ctx context.Context, nc *nats.Conn, home string) *carried {
	hctx, cancel := context.WithCancel(ctx)
	h := &carried{cancel: cancel, done: make(chan struct{})}
	r, fc := c.pipeline(home)
	h.reader = r
	r.Stuck = func(on bool) { h.stuckOn(c.stuck, on) }
	var wg sync.WaitGroup
	wg.Add(2)
	rights := c.waitForRights(hctx, home) // taken now: a reconnect from here on counts
	go func() {
		defer wg.Done()
		if started(hctx, rights) {
			fc.Run(hctx, nc)
		}
	}()
	go func() {
		defer wg.Done()
		if started(hctx, rights) {
			c.read(hctx, nc, h, r)
		}
	}()
	go func() {
		wg.Wait()
		close(h.done)
	}()
	return h
}

// read runs a home's reader until ctx ends: one that stops on an error starts
// again after the retry, or at once when the bridge connects again.
func (c *carrier) read(ctx context.Context, nc *nats.Conn, h *carried, r *reader.Reader) {
	home := r.Home
	channelID := func(ctx context.Context) (string, error) { return c.set.ChannelID(ctx, home) }
	retry := c.retry
	if retry <= 0 {
		retry = carrierRetry
	}
	for ctx.Err() == nil {
		again := c.reconnected.next() // taken first: a reconnect during the run counts
		err := r.Run(ctx, nc, channelID)
		if err == nil || ctx.Err() != nil {
			continue
		}
		// a subscription refused (a right missing): the home waits, the
		// others go on, /healthz names it while it waits
		c.log.Error("bridge: a home stopped; trying again", "home", home, "error", err, "wait", retry.String())
		h.stuckOn(c.stuck, true)
		select {
		case <-ctx.Done():
		case <-time.After(retry):
		case <-again:
		}
		h.stuckOn(c.stuck, false)
	}
}

// started waits for rights; false when ctx ended first (the home stopped while
// it waited: stop() must not wait out the bound).
func started(ctx context.Context, rights <-chan struct{}) bool {
	select {
	case <-rights:
		return true
	case <-ctx.Done():
		return false
	}
}

// waitForRights is closed once the home may start: at once when the credential
// holds its rights, else at the bridge's next connect, after rightsWait, or
// when ctx ends (the home stopped while it waited).
func (c *carrier) waitForRights(ctx context.Context, home string) <-chan struct{} {
	ready := make(chan struct{})
	if c.held == nil || c.held(home) {
		close(ready)
		return ready
	}
	again := c.reconnected.next()
	wait := c.rightsWait
	if wait <= 0 {
		wait = carrierRightsWait
	}
	c.log.Info("bridge: a new home waits for the connect that brings its rights", "home", home, "at_most", wait.String())
	go func() {
		defer close(ready)
		timer := time.NewTimer(wait)
		defer timer.Stop()
		select {
		case <-again:
		case <-ctx.Done():
		case <-timer.C:
			c.log.Warn("bridge: a new home starts without the connect for its rights", "home", home)
		}
	}()
	return ready
}

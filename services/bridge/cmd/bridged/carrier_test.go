package main

import (
	"context"
	"io"
	"log/slog"
	"sync"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/reader"
)

const carrierChatID = "abcdefghij0123456789abcdef"

type built struct {
	mu    sync.Mutex
	calls map[string]int
	ready map[string]chan struct{}
}

func (b *built) count(home string) int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.calls[home]
}

func (b *built) pipeline(home string) (*reader.Reader, *reader.FilterCheck) {
	quiet := slog.New(slog.NewTextHandler(io.Discard, nil))
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.calls == nil {
		b.calls, b.ready = map[string]int{}, map[string]chan struct{}{}
	}
	b.calls[home]++
	ready := make(chan struct{})
	b.ready[home] = ready
	return &reader.Reader{Home: home, Deliver: "deliver.bridge." + home, Stream: "BUS", Log: quiet, Ready: ready},
		&reader.FilterCheck{Home: home, Stream: "BUS", Prefix: "bus", Log: quiet,
			Every: time.Hour, Timeout: 200 * time.Millisecond}
}

func (b *built) readyOf(home string) chan struct{} {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.ready[home]
}

func subsOn(srv *natsserver.Server, subject string) int {
	z, err := srv.Subsz(&natsserver.SubszOptions{Subscriptions: true, Limit: 10000})
	if err != nil {
		return -1
	}
	n := 0
	for _, s := range z.Subs {
		if s.Subject == subject {
			n++
		}
	}
	return n
}

type carrierRig struct {
	srv    *natsserver.Server
	b      *built
	cancel context.CancelFunc
	done   chan struct{}
}

func startCarrier(t *testing.T, set *homes.Set) *carrierRig {
	t.Helper()
	srv := startNATS(t, -1)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	b := &built{}
	c := &carrier{set: set, pipeline: b.pipeline, log: slog.New(slog.NewTextHandler(io.Discard, nil)), retry: time.Hour}
	ctx, cancel := context.WithCancel(context.Background())
	rig := &carrierRig{srv: srv, b: b, cancel: cancel, done: make(chan struct{})}
	go func() {
		defer close(rig.done)
		c.run(ctx, nc)
	}()
	t.Cleanup(func() {
		cancel()
		select {
		case <-rig.done:
		case <-time.After(5 * time.Second):
		}
	})
	return rig
}

func waitReady(t *testing.T, ch chan struct{}) {
	t.Helper()
	select {
	case <-ch:
	case <-time.After(5 * time.Second):
		t.Fatal("reader not subscribed")
	}
}

func activeRec(home string) homes.Record {
	return homes.Record{V: 1, Channel: home, State: homes.Active,
		Bindings: map[string]string{homes.Product: home}, ChatIDs: map[string]string{homes.Product: carrierChatID}}
}

func TestCarrierStartsAPinnedHome(t *testing.T) {
	rig := startCarrier(t, homes.Fixed("a"))
	waitUntil(t, "pipeline for a", func() bool { return rig.b.count("a") == 1 })
	waitReady(t, rig.b.readyOf("a"))
	waitUntil(t, "subscription on deliver.bridge.a", func() bool { return subsOn(rig.srv, "deliver.bridge.a") == 1 })
}

func TestCarrierFollowsAHomeThatJoinsAndLeaves(t *testing.T) {
	set := homes.Directory(nil)
	set.Begin()
	set.Commit()
	rig := startCarrier(t, set)
	time.Sleep(50 * time.Millisecond)
	if rig.b.count("a") != 0 {
		t.Fatal("a pipeline built before the home joined")
	}
	set.Observe(activeRec("a"))
	waitUntil(t, "pipeline for a", func() bool { return rig.b.count("a") == 1 })
	waitReady(t, rig.b.readyOf("a"))
	waitUntil(t, "subscription", func() bool { return subsOn(rig.srv, "deliver.bridge.a") == 1 })

	halted := activeRec("a")
	halted.State = homes.Halted
	set.Observe(halted)
	waitUntil(t, "subscription gone", func() bool { return subsOn(rig.srv, "deliver.bridge.a") == 0 })
	time.Sleep(50 * time.Millisecond)
	if n := rig.b.count("a"); n != 1 {
		t.Fatalf("pipeline built %d times", n)
	}
}

func TestCarriedStuckOnReportsTransitionsOnly(t *testing.T) {
	var got []bool
	report := func(on bool) { got = append(got, on) }
	h := &carried{}
	h.stuckOn(report, false) // no change
	h.stuckOn(report, true)
	h.stuckOn(report, true)
	h.stuckOn(report, false)
	h.stuckOn(report, false)
	h.stuckOn(nil, true) // a nil report does not panic
	if len(got) != 2 || got[0] != true || got[1] != false {
		t.Fatalf("reports %v", got)
	}
}

func TestCarrierStopReportsFalseOnceForAStuckHome(t *testing.T) {
	var mu sync.Mutex
	var got []bool
	c := &carrier{
		log:     slog.New(slog.NewTextHandler(io.Discard, nil)),
		stuck:   func(on bool) { mu.Lock(); got = append(got, on); mu.Unlock() },
		running: map[string]*carried{},
	}
	h := &carried{cancel: func() {}, done: make(chan struct{})}
	close(h.done)
	c.running["a"] = h
	h.stuckOn(c.stuck, true)
	c.stop("a", h)
	h.stuckOn(c.stuck, false) // after the stop: nothing more
	mu.Lock()
	defer mu.Unlock()
	if len(got) != 2 || got[0] != true || got[1] != false {
		t.Fatalf("reports %v", got)
	}
	if len(c.running) != 0 {
		t.Fatal("home still running")
	}
}

func TestCarrierRunReturnsWhenTheContextEnds(t *testing.T) {
	rig := startCarrier(t, homes.Fixed("a"))
	waitReady(t, func() chan struct{} {
		waitUntil(t, "pipeline", func() bool { return rig.b.count("a") == 1 })
		return rig.b.readyOf("a")
	}())
	rig.cancel()
	select {
	case <-rig.done:
	case <-time.After(5 * time.Second):
		t.Fatal("run did not return")
	}
	waitUntil(t, "subscription gone", func() bool { return subsOn(rig.srv, "deliver.bridge.a") == 0 })
}

// #1195, RT-6.36 step 9: a new home the credential does not hold yet waits for the connect that
// brings its rights before its reader subscribes (no Publish Violation on its
// consumer at every new home), and starts anyway after rightsWait.
func TestCarrierWaitsForTheConnectWithANewHomesRights(t *testing.T) {
	srv := startNATS(t, -1)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	for _, x := range []struct {
		name string
		wait time.Duration
		fire bool
	}{
		{name: "the reconnect", wait: time.Hour, fire: true},
		{name: "the bound", wait: 300 * time.Millisecond},
	} {
		t.Run(x.name, func(t *testing.T) {
			set := homes.Directory(nil)
			set.Begin()
			set.Commit()
			b := &built{}
			woke := &reconnects{}
			var mu sync.Mutex
			held := false
			c := &carrier{set: set, pipeline: b.pipeline, log: slog.New(slog.DiscardHandler), retry: time.Hour,
				reconnected: woke, rightsWait: x.wait,
				held: func(string) bool { mu.Lock(); defer mu.Unlock(); return held }}
			ctx, cancel := context.WithCancel(context.Background())
			done := make(chan struct{})
			go func() { defer close(done); c.run(ctx, nc) }()
			defer func() { cancel(); <-done }()
			home := "w" + x.name[4:7]
			set.Observe(activeRec(home))
			waitUntil(t, "pipeline", func() bool { return b.count(home) == 1 })
			time.Sleep(100 * time.Millisecond)
			if n := subsOn(srv, "deliver.bridge."+home); n != 0 {
				t.Fatalf("subscribed before the connect with the rights: %d", n)
			}
			if x.fire {
				mu.Lock()
				held = true
				mu.Unlock()
				woke.fire()
			}
			waitReady(t, b.readyOf(home))
			waitUntil(t, "subscription", func() bool { return subsOn(srv, "deliver.bridge."+home) == 1 })
		})
	}
}

// #1195, RT-6.36 step 9: a home that leaves while it waits for its rights stops
// at once; the carrier does not wait out the bound with its lock held.
func TestCarrierStopsAHomeThatWaitsForItsRights(t *testing.T) {
	srv := startNATS(t, -1)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	set := homes.Directory(nil)
	set.Begin()
	set.Commit()
	b := &built{}
	c := &carrier{set: set, pipeline: b.pipeline, log: slog.New(slog.DiscardHandler), retry: time.Hour,
		reconnected: &reconnects{}, rightsWait: time.Hour, held: func(string) bool { return false }}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); c.run(ctx, nc) }()
	set.Observe(activeRec("w"))
	waitUntil(t, "pipeline", func() bool { return b.count("w") == 1 })
	halted := activeRec("w")
	halted.State = homes.Halted
	set.Observe(halted)
	waitUntil(t, "the waiting home stopped", func() bool {
		c.mu.Lock()
		defer c.mu.Unlock()
		return c.running["w"] == nil
	})
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the carrier did not stop")
	}
}

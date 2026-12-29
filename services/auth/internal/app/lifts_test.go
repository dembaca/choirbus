package app

import (
	"context"
	"encoding/json"
	"log/slog"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// startLifts lifts what an earlier process left paused (RT-6.35 step 3a), and its wait returns
// with nothing left running.
func TestStartLiftsLiftsAnEarlierProcessesPauses(t *testing.T) {
	nc := natsLab(t)
	mgr, err := consumers.New(nc, consumers.Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler),
		PauseAfterLoss: 100 * time.Millisecond})
	must(t, err)
	ctx, stop := context.WithTimeout(context.Background(), 20*time.Second)
	defer stop()
	must(t, mgr.EnsureStreams(ctx))
	must(t, mgr.Reconcile(consumers.AfterLoss(ctx, true), "agent-a", "alice", "alice", []string{"dev"}, "dev", nil))
	paused := func() bool {
		m, err := nc.Request("$JS.API.CONSUMER.INFO.BUS.agent-a_dm", nil, 2*time.Second)
		must(t, err)
		if !json.Valid(m.Data) || strings.Contains(string(m.Data), `"error"`) {
			t.Fatalf("no consumer: %s", m.Data)
		}
		return strings.Contains(string(m.Data), `"pause_until"`)
	}
	time.Sleep(300 * time.Millisecond)
	if !paused() {
		t.Fatal("not made paused, or lifted by nobody")
	}
	next, err := consumers.New(nc, consumers.Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler)})
	must(t, err)
	wait := startLifts(ctx, stop, next)
	for end := time.Now().Add(5 * time.Second); paused(); time.Sleep(20 * time.Millisecond) {
		if time.Now().After(end) {
			t.Fatal("not lifted after the next start")
		}
	}
	wait()
	if ctx.Err() == nil {
		t.Fatal("the wait did not stop it")
	}
}

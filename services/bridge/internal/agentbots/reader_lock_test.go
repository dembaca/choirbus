package agentbots

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
)

// RT-6.67 step 11: a wait for the reader's lock ends with the request's context.
func TestRT667TheReadersLockWaitEndsWithTheContext(t *testing.T) {
	_, b, _, _, _ := sweepWorld(t)
	e := b.entry("agent-a")
	e.rmu.Lock()
	defer e.rmu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	done := make(chan error, 1)
	go func() {
		_, _, err := b.ReaderCounted(ctx, "agent-a")
		done <- err
	}()
	select {
	case err := <-done:
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("the wait ended with %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the wait for the reader's lock outlived its context")
	}
}

// RT-6.67 step 11: an owner check cut by its caller's own end counts as no failed
// check: the next use asks again.
func TestRT667AnOwnerCheckCutByItsCallerIsNoFailure(t *testing.T) {
	f, b, _, c, _ := sweepWorld(t)
	if _, err := b.Reader(context.Background(), "agent-a"); err != nil {
		t.Fatal(err)
	}
	c.add(ReaderRecheck + time.Second)
	ctx, cancel := context.WithCancel(context.Background())
	cut := mm.WithThrottle(ctx, func(context.Context) { cancel() }) // ended before the owner check goes
	_, _ = b.Reader(cut, "agent-a")
	f.mu.Lock()
	before := f.userReads["alice"]
	f.mu.Unlock()
	if cl, err := b.Reader(context.Background(), "agent-a"); err != nil || cl == nil {
		t.Fatalf("the next use: %v", err)
	}
	f.mu.Lock()
	asked := f.userReads["alice"] - before
	f.mu.Unlock()
	if asked != 1 {
		t.Fatalf("the owner asked %d times after a cut check", asked)
	}
}

// RT-6.67 step 1: a lookup of the bot's name that Mattermost itself does not answer
// (a 404 without its error id) is no "no such bot": the cleanup of earlier reader
// tokens stays owed and goes at the next call.
func TestRT667ABareNotFoundKeepsTheCleanupOwed(t *testing.T) {
	f := newFake(t)
	snap := presence.New()
	snap.Observed("agent-a", "alice~x", "", presence.Online, t0)
	b := newBots(t, f, snap)
	if b.Bot(context.Background(), "agent-a", "home") == nil {
		t.Fatal("no bot")
	}
	id := botID(f, "bb-agent-a")
	if _, err := b.Reader(context.Background(), "agent-a"); err != nil {
		t.Fatal(err)
	}
	o := aliceRecord()
	restarted := newBotsOf(t, f, snap, o) // the first process died holding it
	delete(o, "alice.x")
	f.mu.Lock()
	f.bareNames = map[string]bool{"bb-agent-a": true}
	f.mu.Unlock()
	_, _ = restarted.Reader(context.Background(), "agent-a")
	if n := readerTokens(f, id); n != 1 {
		t.Fatalf("revoked without an answer: %d", n)
	}
	f.mu.Lock()
	f.bareNames = nil
	f.mu.Unlock()
	_, _ = restarted.Reader(context.Background(), "agent-a")
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("the owed cleanup: %d active", n)
	}
}

// RT-6.67 step 1: past 4,096 owners the owner checks drop only those that can keep
// no reader any more (older than OwnerUnconfirmed); the others stay.
func TestRT667TheOwnerChecksDropOnlyTheStale(t *testing.T) {
	_, b, _, c, _ := sweepWorld(t)
	now := c.now()
	b.mu.Lock()
	b.ownerChecks = map[string]ownerCheck{"stale": {at: now.Add(-OwnerUnconfirmed - time.Minute), active: true}}
	for i := range 4096 {
		b.ownerChecks[fmt.Sprint("owner-", i)] = ownerCheck{at: now, active: true}
	}
	b.mu.Unlock()
	n := 0
	if _, err := b.ownerActive(context.Background(), "alice", &n); err != nil {
		t.Fatal(err)
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if _, ok := b.ownerChecks["stale"]; ok {
		t.Fatal("the stale check stays")
	}
	if len(b.ownerChecks) != 4096+1 {
		t.Fatalf("%d checks kept, want the 4,096 fresh and alice's", len(b.ownerChecks))
	}
}

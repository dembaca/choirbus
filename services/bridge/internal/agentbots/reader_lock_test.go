package agentbots

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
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

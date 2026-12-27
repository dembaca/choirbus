package directdm

import (
	"context"
	"errors"
	"net/http"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// hangBot's DirectChannel blocks for a user in hang until release is closed;
// it counts the calls in flight per user and records the most at once.
type hangBot struct {
	release chan struct{}
	mu      sync.Mutex
	hang    map[string]bool
	inside  map[string]int
	most    int
	calls   atomic.Int32
}

func newHangBot(hang ...string) *hangBot {
	b := &hangBot{hang: map[string]bool{}, release: make(chan struct{}), inside: map[string]int{}}
	for _, u := range hang {
		b.hang[u] = true
	}
	return b
}

func (b *hangBot) DirectChannel(_ context.Context, user string) (string, error) {
	b.calls.Add(1)
	b.mu.Lock()
	b.inside[user]++
	b.most = max(b.most, b.inside[user])
	hang := b.hang[user]
	b.hang[user] = false // only the first call to a user hangs
	b.mu.Unlock()
	defer func() {
		b.mu.Lock()
		b.inside[user]--
		b.mu.Unlock()
	}()
	if hang {
		<-b.release
	} else {
		time.Sleep(5 * time.Millisecond)
	}
	return "dm-" + user, nil
}

// started waits until b had n calls.
func (b *hangBot) started(n int32) {
	for b.calls.Load() < n {
		time.Sleep(time.Millisecond)
	}
}

// RT-6.13 step 7: concurrent opens for one pair run one at a time.
func TestRT613OpensForOnePairRunOneAtATime(t *testing.T) {
	var l Locks
	b := newHangBot()
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := l.Open(context.Background(), b, "alice"); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
	if b.most != 1 {
		t.Fatalf("calls in flight at once: %d", b.most)
	}
}

// RT-6.13 step 7: a hung open to one person holds no open to another person,
// nor one of another bot to the same person.
func TestRT613AHungOpenForOnePersonBlocksNoOther(t *testing.T) {
	l := Locks{Wait: time.Hour}
	a := newHangBot("alice")
	defer close(a.release)
	go func() { _, _ = l.Open(context.Background(), a, "alice") }()
	a.started(1)
	other := newHangBot()
	for _, c := range []struct {
		bot  Opener
		user string
	}{{a, "bob"}, {other, "alice"}} {
		done := make(chan error, 1)
		go func() { _, err := l.Open(context.Background(), c.bot, c.user); done <- err }()
		select {
		case err := <-done:
			if err != nil {
				t.Fatal(err)
			}
		case <-time.After(2 * time.Second):
			t.Fatalf("the open to %s waited for the hung one to alice", c.user)
		}
	}
}

// RT-6.13 step 7: a waiter behind a hung open gives up when its ctx ends,
// without calling Mattermost.
func TestRT613AWaiterGivesUpWhenItsContextEnds(t *testing.T) {
	l := Locks{Wait: time.Hour}
	a := newHangBot("alice")
	defer close(a.release)
	go func() { _, _ = l.Open(context.Background(), a, "alice") }()
	a.started(1)
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	done := make(chan error, 1)
	go func() { _, err := l.Open(ctx, a, "alice"); done <- err }()
	select {
	case err := <-done:
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("the waiter's error: %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the waiter did not give up when its ctx ended")
	}
	if n := a.calls.Load(); n != 1 {
		t.Fatalf("calls to Mattermost: %d", n)
	}
}

// RT-6.13 step 7: the wait is bounded: past it a waiter calls anyway.
func TestRT613TheWaitIsBounded(t *testing.T) {
	l := Locks{Wait: 50 * time.Millisecond}
	a := newHangBot("alice")
	defer close(a.release)
	go func() { _, _ = l.Open(context.Background(), a, "alice") }()
	a.started(1)
	done := make(chan error, 1)
	go func() { _, err := l.Open(context.Background(), a, "alice"); done <- err }()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the waiter waited past the bound")
	}
}

// RT-6.13 step 7: an entry lives only while someone holds or waits for it.
func TestRT613TheLocksShrinkToNothing(t *testing.T) {
	var l Locks
	b := newHangBot()
	var wg sync.WaitGroup
	for i := range 50 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, _ = l.Open(context.Background(), b, string(rune('a'+i%5)))
		}()
	}
	wg.Wait()
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, _ = l.Open(ctx, b, "z") // one that gave up leaves nothing either
	if n := l.size(); n != 0 {
		t.Fatalf("entries left: %d", n)
	}
}

func status(code int) error {
	return &mm.StatusError{Status: code, Err: errors.New(http.StatusText(code))}
}

// posts answers with errs in turn, then with a post id; it counts the calls.
func posts(n *int, errs ...error) func() (string, error) {
	return func() (string, error) {
		*n++
		if *n <= len(errs) {
			return "", errs[*n-1]
		}
		return "post", nil
	}
}

// RT-6.13 step 7: a 403 right after the open is tried once more; other errors
// and a second 403 are not.
func TestRT613APostRefusedWith403IsTriedOnceMore(t *testing.T) {
	old := RetryAfter
	RetryAfter = time.Millisecond
	defer func() { RetryAfter = old }()
	cases := []struct {
		name  string
		errs  []error
		calls int
		ok    bool
	}{
		{"403 then posted", []error{status(403)}, 2, true},
		{"403 twice", []error{status(403), status(403)}, 2, false},
		{"500", []error{status(500)}, 1, false},
		{"400", []error{status(400)}, 1, false},
		{"no status", []error{errors.New("network")}, 1, false},
		{"posted", nil, 1, true},
	}
	for _, c := range cases {
		n := 0
		id, err := PostOpened(context.Background(), posts(&n, c.errs...))
		if n != c.calls || (err == nil) != c.ok || (c.ok && id != "post") {
			t.Errorf("%s: %d calls, %q, %v", c.name, n, id, err)
		}
		if !c.ok && !errors.Is(err, c.errs[len(c.errs)-1]) {
			t.Errorf("%s: not the last error: %v", c.name, err)
		}
	}
}

// RT-6.13 step 7: ctx ending in the pause returns the 403 without a retry.
func TestRT613TheRetryPauseEndsWithTheContext(t *testing.T) {
	old := RetryAfter
	RetryAfter = time.Hour
	defer func() { RetryAfter = old }()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	n := 0
	if _, err := PostOpened(ctx, posts(&n, status(403))); err == nil || n != 1 {
		t.Fatalf("%d calls, %v", n, err)
	}
}

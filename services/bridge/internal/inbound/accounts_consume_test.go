package inbound

import (
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"
)

// RT-6.42 step 3: a record that cannot be read unbinds the person it was for,
// and the read goes on - the next good record binds them again.
func TestAnIdentityRecordThatDoesNotDecodeUnbindsAndTheReadGoesOn(t *testing.T) {
	l := newLab(t)
	l.record(t, aliceID, "alice", true)
	l.publishIdentity(t, "alice", "{not a record", aliceID, "")
	l.record(t, aliceID, "alice", true)
	if !l.acc.CaughtUp() {
		t.Fatal("the read did not go on after a record that does not decode")
	}
}

// RT-6.42 step 3: records written before the reader starts are read before the
// records count as read. The read is logged once, when it is whole - a record
// that came in earlier must not make the rest of the backlog look read.
func TestTheBacklogIsReadBeforeTheRecordsCountAsRead(t *testing.T) {
	l := newLabBase(t)
	var buf strings.Builder
	var mu sync.Mutex
	l.acc.Log = slog.New(slog.NewTextHandler(writerFunc(func(p []byte) (int, error) {
		mu.Lock()
		defer mu.Unlock()
		return buf.Write(p)
	}), nil))
	for _, rec := range [][3]string{{"alice", "sub-alice", "alice"}, {"bob", "sub-bob", "bob"},
		{"zed", "sub-zed", "zed"}} {
		if err := l.nc.Publish("presence.identity."+rec[0]+".v1",
			[]byte(identityBody(rec[1], rec[2], "", true))); err != nil {
			t.Fatal(err)
		}
	}
	l.startReader(t, false)
	waitUntil(t, "the backlog to be read", func() bool { return l.acc.CaughtUp() })
	mu.Lock()
	out := buf.String()
	mu.Unlock()
	if n := strings.Count(out, "the identity records are read"); n != 1 {
		t.Fatalf("the read is logged %d times, want once:\n%s", n, out)
	}
	if !strings.Contains(out, "identities=3") {
		t.Fatalf("the read was complete before its backlog:\n%s", out)
	}
	for _, uid := range []string{aliceID, bobID, "zzzzzzzzzzzzzzzzzzzzzzzzzz"} {
		if got := anchorOf(t, l.acc, uid); got == "" {
			t.Fatalf("%s is unbound at caught up", uid)
		}
	}
}

// writerFunc is a slog writer over a function.
type writerFunc func([]byte) (int, error)

func (w writerFunc) Write(p []byte) (int, error) { return w(p) }

// waitUntil fails unless ok turns true within the deadline.
func waitUntil(t *testing.T, what string, ok func() bool) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for !ok() {
		if time.Now().After(deadline) {
			t.Fatalf("waited for %s", what)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

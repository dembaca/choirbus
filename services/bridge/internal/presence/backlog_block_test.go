package presence

import (
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"
)

// blockWriter is a slog writer that stops the writing goroutine on its nth
// write, until the test lets it go: the reader can be held between two records
// from outside, without a seam in it.
type blockWriter struct {
	t       *testing.T
	mu      sync.Mutex
	once    sync.Once
	n, at   int
	want    string // the line the test means to hold on
	blocked chan struct{}
	release chan struct{}
}

// newBlockWriter blocks the reader on its at-th write, and only on a write that
// carries want: the reader can log before the first record, and a hold there
// would leave every assertion after it true for the wrong reason.
// The test frees it in a cleanup registered after the reader started, so a
// failed assertion still lets the reader go before its stop waits for it.
func newBlockWriter(t *testing.T, at int, want string) *blockWriter {
	t.Helper()
	return &blockWriter{t: t, at: at, want: want, blocked: make(chan struct{}), release: make(chan struct{})}
}

// free lets the blocked reader go, once.
func (w *blockWriter) free() { w.once.Do(func() { close(w.release) }) }

func (w *blockWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	w.n++
	hit := w.n == w.at
	w.mu.Unlock()
	if hit {
		if !strings.Contains(string(p), w.want) {
			w.t.Errorf("the reader was held on %.120q, not on %.40q: the test proves nothing here", p, w.want)
		}
		close(w.blocked)
		<-w.release
	}
	return len(p), nil
}

// reached waits until the writer blocks the reader.
func (w *blockWriter) reached(t *testing.T) {
	t.Helper()
	select {
	case <-w.blocked:
	case <-time.After(10 * time.Second):
		t.Fatal("the reader never reached the record the test holds it on")
	}
}

// TestTheMembershipsCountAsReadOnlyAfterTheBacklog holds the reader in the
// middle of a backlog, on the log line of a record that does not decode, and
// asks the snapshot whether the read is complete: it must not be. The record
// after the break is the proof that a read which closed early would have said
// so - caught on every record closes it before this point.
func TestTheMembershipsCountAsReadOnlyAfterTheBacklog(t *testing.T) {
	l := newMemberLab(t)
	w := newBlockWriter(t, 1, "does not decode")
	l.r.Log = slog.New(slog.NewTextHandler(w, nil))
	mustPublish(t, l.nc, "presence.member.home.agent-a", `{"v":1}`)
	mustPublish(t, l.nc, "presence.member.home.agent-x", `{"v":9}`) // the break: logged, dropped
	mustPublish(t, l.nc, "presence.member.guest.agent-b", `{"v":1}`)
	l.start(t)
	t.Cleanup(w.free) // after the reader's own cleanup, so it runs first
	w.reached(t)
	if l.snap.MembersRead() {
		t.Fatal("the memberships count as read with a record of the backlog still to come")
	}
	w.free()
	l.waitCaughtUp(t)
	if !l.snap.MembersRead() {
		t.Fatal("the memberships never count as read")
	}
	if !l.snap.MemberFresh("guest", "agent-b") {
		t.Fatal("the record after the break was not read")
	}
}

// TestTheAttestationsCountAsReadOnlyAfterTheBacklog is the same for the
// attestations: held at a record that does not decode, Read must still be
// false, and true only once the backlog behind it is in.
func TestTheAttestationsCountAsReadOnlyAfterTheBacklog(t *testing.T) {
	l := newAttestLab(t)
	w := newBlockWriter(t, 1, "does not decode")
	l.r.Log = slog.New(slog.NewTextHandler(w, nil))
	l.publish(t, "coder", "alice")
	mustPublish(t, l.nc, "presence.attest.broken.v1", "{not a record") // the break: logged, dropped
	l.publish(t, "third", "alice")
	l.start(t)
	t.Cleanup(w.free) // after the reader's own cleanup, so it runs first
	w.reached(t)
	if l.at.Read() {
		t.Fatal("the attestations count as read with a record of the backlog still to come")
	}
	w.free()
	l.waitCaughtUp(t)
	if !l.at.Read() {
		t.Fatal("the attestations never count as read")
	}
	if _, ok := l.at.Get("third"); !ok {
		t.Fatal("the record after the break was not read")
	}
}

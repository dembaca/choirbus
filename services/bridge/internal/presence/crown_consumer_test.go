package presence

import (
	"context"
	"io"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

func TestTheClaimsReaderReplaysTheClaims(t *testing.T) {
	nc, js := natsJS(t, jetstream.StreamConfig{Name: "PRESENCE", Subjects: []string{"presence.>"},
		NoAck: true, MaxMsgsPerSubject: 1, Storage: jetstream.MemoryStorage})
	_ = js
	mustPublish(t, nc, "presence.crown.home.agent-a", `{"v":1}`)
	mustPublish(t, nc, "presence.crown.home.agent-b", `{"v":1}`)
	mustPublish(t, nc, "presence.crown.other.agent-c", `{"v":1}`)
	mustPublish(t, nc, "presence.crown.home.agent-d", `not a json object`)
	waitStored(t, nc, "PRESENCE", 4)

	claims := &Claims{}
	r := &ClaimsReader{Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Deliver: "deliver.bridge.crown",
		Stream: "PRESENCE", Into: claims, Ready: make(chan struct{}), CaughtUp: make(chan struct{}),
		Heartbeat: 100 * time.Millisecond, Inactive: 500 * time.Millisecond}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- r.Run(ctx, nc) }()
	select {
	case <-r.CaughtUp:
	case <-time.After(10 * time.Second):
		t.Fatal("the claims were not read")
	}
	if !claims.Read() {
		t.Fatal("not read after CaughtUp")
	}
	if got := claims.Claimants("home"); !slices.Equal(got, []string{"agent-a", "agent-b"}) {
		t.Fatalf("claimants %v", got)
	}
	if got := claims.Claimants("other"); !slices.Equal(got, []string{"agent-c"}) {
		t.Fatalf("other %v", got)
	}
	snap := New()
	fresh(snap, time.Now(), "agent-a", "agent-b", "agent-c", "agent-d")
	if got := claims.Holder("home", snap, 90*time.Second, nil); got != "agent-a" {
		t.Fatalf("holder %q", got)
	}
	cancel()
	<-done
}

// RT-6.38 step 11 (#390): a claim lost on the way marks the claims unread until the next
// replay's end, and the real reader commits again by itself, also after the bridge's
// connection dropped (the disconnect handler's Unread) with nothing lost.
func TestTheClaimsReaderCommitsAgainAndMarksALostClaimUnread(t *testing.T) {
	nc, _ := natsJS(t, jetstream.StreamConfig{Name: "PRESENCE", Subjects: []string{"presence.>"},
		NoAck: true, MaxMsgsPerSubject: 1, Storage: jetstream.MemoryStorage})
	mustPublish(t, nc, "presence.crown.home.agent-a", `{"v":1}`)
	waitStored(t, nc, "PRESENCE", 1)
	claims := &Claims{}
	watch := readWatch{t, claims}
	silent := newLogSeen("the consumer went silent")
	r := &ClaimsReader{Log: slog.New(silent), Deliver: "deliver.bridge.crown",
		Stream: "PRESENCE", Into: claims, Ready: make(chan struct{}), CaughtUp: make(chan struct{}),
		Heartbeat: 100 * time.Millisecond, Inactive: 500 * time.Millisecond}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- r.Run(ctx, nc) }()
	select {
	case <-r.CaughtUp:
	case <-time.After(10 * time.Second):
		t.Fatal("the claims were not read")
	}
	// a dropped connection: the handler marks the claims unread; the next idle heartbeat
	// with nothing lost commits them again
	claims.Unread()
	watch.until(true, 5*time.Second, "after the connection dropped")
	// a claim lost on the way: an idle heartbeat that names a later consumer sequence than read
	publishLostHeartbeat(t, nc)
	// the old consumer is still there, so the new one cannot be made for a while: unread stays
	watch.until(false, 2*time.Second, "after a claim was lost")
	watch.until(true, 10*time.Second, "after the new consumer's replay")
	// a half-open connection: the consumer is gone and nothing arrives, no disconnect is raised.
	// The new consumer is made at once, so the unread stretch lasts only milliseconds: wait for
	// the reader's own word that it went silent, which lost() logs right before Unread() (that
	// lost() marks the claims unread is TestLostMarksTheClaimsUnread's)
	deleteClaimsConsumer(t, nc)
	select {
	case <-silent.seen:
	case <-time.After(5 * time.Second):
		t.Fatal("the reader never said the consumer went silent")
	}
	watch.until(true, 10*time.Second, "after the replay of the consumer made after the silence")
	cancel()
	<-done
}

// TestLostMarksTheClaimsUnread: what the reader logs as lost marks the claims unread at once.
func TestLostMarksTheClaimsUnread(t *testing.T) {
	claims := &Claims{}
	claims.Begin()
	claims.Commit()
	if !claims.Read() {
		t.Fatal("not read after Commit")
	}
	silent := newLogSeen("went silent")
	r := &ClaimsReader{Log: slog.New(silent), Into: claims}
	r.lost("crown claims: the consumer went silent; making a new one")
	if claims.Read() {
		t.Fatal("still read after lost")
	}
	select {
	case <-silent.seen:
	default:
		t.Fatal("lost logged nothing")
	}
}

// logSeen is a slog.Handler that closes seen once a record's message holds want.
type logSeen struct {
	want string
	seen chan struct{}
	once *sync.Once
}

func newLogSeen(want string) logSeen {
	return logSeen{want: want, seen: make(chan struct{}), once: &sync.Once{}}
}

func (h logSeen) Enabled(context.Context, slog.Level) bool { return true }

func (h logSeen) Handle(_ context.Context, r slog.Record) error {
	if strings.Contains(r.Message, h.want) {
		h.once.Do(func() { close(h.seen) })
	}
	return nil
}

func (h logSeen) WithAttrs([]slog.Attr) slog.Handler { return h }
func (h logSeen) WithGroup(string) slog.Handler      { return h }

// readWatch watches a Claims' Read() in a test.
type readWatch struct {
	t      *testing.T
	claims *Claims
}

// until waits until Read() is want.
func (w readWatch) until(want bool, within time.Duration, what string) {
	w.t.Helper()
	for end := time.Now().Add(within); time.Now().Before(end); time.Sleep(5 * time.Millisecond) {
		if w.claims.Read() == want {
			return
		}
	}
	w.t.Fatalf("%s: Read() never became %v", what, want)
}

// publishLostHeartbeat sends the reader's consumer an idle heartbeat that names a later
// consumer sequence than it read (a claim lost on the way).
func publishLostHeartbeat(t *testing.T, nc *nats.Conn) {
	t.Helper()
	js, err := nc.JetStream()
	if err != nil {
		t.Fatal(err)
	}
	info, err := js.ConsumerInfo("PRESENCE", ClaimsConsumer)
	if err != nil {
		t.Fatal(err)
	}
	hb := &nats.Msg{Subject: info.Config.DeliverSubject, Header: nats.Header{}}
	hb.Header.Set("Status", "100")
	hb.Header.Set("Description", "Idle Heartbeat")
	hb.Header.Set("Nats-Last-Consumer", "7") // the consumer sent seven, the reader read none
	if err := nc.PublishMsg(hb); err != nil {
		t.Fatal(err)
	}
}

// deleteClaimsConsumer deletes the reader's consumer: nothing arrives any more and no
// disconnect is raised (a half-open connection).
func deleteClaimsConsumer(t *testing.T, nc *nats.Conn) {
	t.Helper()
	js, err := nc.JetStream()
	if err != nil {
		t.Fatal(err)
	}
	if err := js.DeleteConsumer("PRESENCE", ClaimsConsumer); err != nil {
		t.Fatal(err)
	}
}

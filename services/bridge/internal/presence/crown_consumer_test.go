package presence

import (
	"context"
	"io"
	"log/slog"
	"slices"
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
	claims := &Claims{}
	watch := readWatch{t, claims}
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
	// a dropped connection: the handler marks the claims unread; the next idle heartbeat
	// with nothing lost commits them again
	claims.Unread()
	watch.until(true, 5*time.Second, "after the connection dropped")
	// a claim lost on the way: an idle heartbeat that names a later consumer sequence than read
	publishLostHeartbeat(t, nc)
	// the old consumer is still there, so the new one cannot be made for a while: unread stays
	watch.until(false, 2*time.Second, "after a claim was lost")
	watch.until(true, 10*time.Second, "after the new consumer's replay")
	// a half-open connection: the consumer is gone and nothing arrives, no disconnect is raised
	// the new consumer is made at once, so the unread stretch is short: sample it closely
	sawUnread, stopSampling := sampleUnread(claims)
	defer stopSampling()
	deleteClaimsConsumer(t, nc)
	select {
	case <-sawUnread:
	case <-time.After(5 * time.Second):
		t.Fatal("the claims never counted as unread after the consumer went silent")
	}
	watch.until(true, 10*time.Second, "after the replay of the consumer made after the silence")
	cancel()
	<-done
}

// sampleUnread closes its first channel when claims.Read() is seen false; the stop function
// ends the sampling (a stretch of unread of a few milliseconds is caught by sampling closely).
func sampleUnread(claims *Claims) (<-chan struct{}, func()) {
	saw, stop := make(chan struct{}), make(chan struct{})
	go func() {
		for claims.Read() {
			select {
			case <-stop:
				return
			case <-time.After(20 * time.Microsecond):
			}
		}
		close(saw)
	}()
	return saw, func() { close(stop) }
}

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

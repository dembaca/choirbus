package presence

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"strings"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

// attestLab is a server with the PRESENCE stream and an AttestReader over it.
type attestLab struct {
	nc *nats.Conn
	js jetstream.JetStream
	at *Attestations
	r  *AttestReader
}

// newAttestLab starts a server with the attestations stream; the reader is made
// but not started, so a test can write a record before it runs.
func newAttestLab(t *testing.T) *attestLab {
	t.Helper()
	srv, err := natsserver.NewServer(&natsserver.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := js.CreateStream(context.Background(), jetstream.StreamConfig{Name: "PRESENCE",
		Subjects: []string{"presence.>"}, NoAck: true, MaxMsgsPerSubject: 5,
		Storage: jetstream.MemoryStorage}); err != nil {
		t.Fatal(err)
	}
	l := &attestLab{nc: nc, js: js, at: &Attestations{Now: time.Now}}
	l.r = &AttestReader{Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Deliver: "deliver.bridge.attest",
		Stream: "PRESENCE", Into: l.at, CaughtUp: make(chan struct{}),
		Heartbeat: 100 * time.Millisecond, Inactive: 500 * time.Millisecond}
	return l
}

// start runs the reader; the returned function stops it.
func (l *attestLab) start(t *testing.T) func() {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- l.r.Run(ctx, l.nc) }()
	t.Cleanup(func() { cancel(); <-done })
	return cancel
}

// waitCaughtUp waits until the reader says the records are read.
func (l *attestLab) waitCaughtUp(t *testing.T) {
	t.Helper()
	select {
	case <-l.r.CaughtUp:
	case <-time.After(10 * time.Second):
		t.Fatal("the attestations were never read")
	}
}

// publish writes one attestation of agent, owned by owner.
func (l *attestLab) publish(t *testing.T, agent, owner string) {
	t.Helper()
	far := fmt.Sprint(time.Now().Add(time.Hour).Unix())
	mustPublish(t, l.nc, "presence.attest."+agent+".v1",
		strings.NewReplacer(`"coder"`, `"`+agent+`"`, `"alice"`, `"`+owner+`"`).Replace(
			attestBody(map[string]string{"iat": `1`, "exp": far})))
}

// TestAnAttestationThatDoesNotDecodeIsSkippedAndTheReadGoesOn: a record whose
// body is no attestation v1 names no agent when its subject names none, and it
// puts the agent it was for under doubt when the subject does name one - the
// read goes on either way, and the snapshot still counts as read.
func TestAnAttestationThatDoesNotDecodeIsSkippedAndTheReadGoesOn(t *testing.T) {
	l := newAttestLab(t)
	l.publish(t, "coder", "alice")
	l.publish(t, "third", "alice")
	mustPublish(t, l.nc, "presence.attest.broken.v1", "{not a record") // an agent nobody could name
	l.start(t)
	l.waitCaughtUp(t)
	if _, ok := l.at.Get("coder"); !ok {
		t.Fatal("a readable record beside the broken one was not read")
	}
	if _, ok := l.at.Get("broken"); ok {
		t.Fatal("a record that does not decode named an agent")
	}
	if _, ok := l.at.Last("broken"); ok {
		t.Fatal("a record that does not decode is the agent's newest")
	}
	if !l.at.Read() {
		t.Fatal("the read did not count as complete after a record that does not decode")
	}
	// a broken record on a known agent's own subject: the oldest readable record
	// is still there for Get, but the newest is in doubt, so Last gives none
	mustPublish(t, l.nc, "presence.attest.coder.v1", "{not a record")
	until(t, func() bool { _, ok := l.at.Last("coder"); return !ok })
	if _, ok := l.at.Get("coder"); !ok {
		t.Fatal("the older readable record went with the broken one")
	}
	l.publish(t, "late", "alice")
	until(t, func() bool { _, ok := l.at.Get("late"); return ok })
}

// TestAGoneAttestConsumerIsMadeAgain: with its consumer deleted, the reader
// notices the silence, makes a new one and reads the attestations again.
func TestAGoneAttestConsumerIsMadeAgain(t *testing.T) {
	l := newAttestLab(t)
	l.publish(t, "coder", "alice")
	l.start(t)
	l.waitCaughtUp(t)
	name, first := attestConsumer(l, t)
	if name == "" {
		t.Fatal("no attest consumer")
	}
	if err := l.js.DeleteConsumer(context.Background(), "PRESENCE", name); err != nil {
		t.Fatal(err)
	}
	l.publish(t, "late", "alice")
	until(t, func() bool { _, ok := l.at.Get("late"); return ok })
	_, again := attestConsumer(l, t)
	if again == "" || again == first {
		t.Fatalf("the deliver subject after a delete: %q (was %q)", again, first)
	}
}

// attestConsumer is the reader's consumer: its name and deliver subject, both
// "" while there is none.
func attestConsumer(l *attestLab, t *testing.T) (name, deliver string) {
	t.Helper()
	st, err := l.js.Stream(context.Background(), "PRESENCE")
	if err != nil {
		t.Fatal(err)
	}
	for info := range st.ListConsumers(context.Background()).Info() {
		if info.Name == AttestConsumer {
			name, deliver = info.Name, info.Config.DeliverSubject
		}
	}
	return name, deliver
}

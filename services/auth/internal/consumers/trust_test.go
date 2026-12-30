package consumers

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// The TRUST stream's creation request says what ADR-024 says: its own subjects,
// file storage, 90 days, 32 per subject, 8192 bytes a message, 256 MiB with the
// oldest discarded.
func TestTheTrustStreamDefinition(t *testing.T) {
	var got map[string]any
	if err := json.Unmarshal([]byte(TrustStreamJSON("tr", 0)), &got); err != nil {
		t.Fatal(err)
	}
	for k, want := range map[string]any{
		"name": "TRUST", "storage": "file", "retention": "limits", "discard": "old", "no_ack": true,
		"max_age": float64(90 * 24 * time.Hour), "max_bytes": float64(256 << 20), "max_msg_size": float64(8192),
		"max_msgs_per_subject": float64(32), "num_replicas": float64(1), "deny_delete": true, "deny_purge": true,
	} {
		if got[k] != want {
			t.Errorf("%s = %v, want %v", k, got[k], want)
		}
	}
	if subs, _ := got["subjects"].([]any); len(subs) != 1 || subs[0] != "tr.>" {
		t.Errorf("subjects %v", got["subjects"])
	}
	if err := json.Unmarshal([]byte(TrustStreamJSON("tr", 1<<20)), &got); err != nil || got["max_bytes"] != float64(1<<20) {
		t.Errorf("max_bytes %v, %v", got["max_bytes"], err)
	}
}

// The TRUST prefix must differ from every other one.
func TestTheTrustPrefixMustDiffer(t *testing.T) {
	for _, p := range []string{"bus", "presence", "stats", "goals", "req", "askcards", "prompt", DeliverPrefix, "a.b", "a*"} {
		if _, err := New(nil, Config{Bus: "bus", Presence: "presence", Stats: "stats", Goals: "goals", Req: "req", AskCards: "askcards", Trust: p}); err == nil {
			t.Errorf("trust prefix %q accepted", p)
		}
	}
	cfg := Config{Bus: "bus", Presence: "presence"}
	cfg.defaults()
	if cfg.Trust != DefaultTrustPrefix || cfg.checkPrefixes() != nil {
		t.Errorf("the default trust prefix %q: %v", cfg.Trust, cfg.checkPrefixes())
	}
}

// An agent whose home is one of its channels gets a trust consumer from the
// start of the stream on its home's subject (the owners' own keys; the invitees'
// <trust>.in.<home>.* is no filter since 0.123.0); none without a home, for a
// guest channel's sake, or while the carrier is off.
func TestAnAgentsTrustConsumerNamesItsHomeOnly(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence", Stats: "stats", Trust: "trust"}}
	find := func(home string, channels []string) *spec {
		for _, w := range m.desired("agent-a", "alice", home, channels, true, true) {
			if w.trust {
				return &w
			}
		}
		return nil
	}
	w := find("home", []string{"home", "ga"})
	if w == nil || w.stream != TrustStream || w.name != "agent-a_trust" || w.deliver != "deliver.agent-a.trust" ||
		!slices.Equal(w.filters, []string{"trust.home.*"}) {
		t.Fatalf("trust consumer %+v", w)
	}
	if c := m.config(*w, "agent-a", owned{"alice", Identity{}}, nil); c.DeliverPolicy != nats.DeliverAllPolicy {
		t.Errorf("deliver policy %v, want all", c.DeliverPolicy)
	}
	if find("", []string{"home"}) != nil || find("other", []string{"home"}) != nil {
		t.Error("a trust consumer without a home granted")
	}
	for _, f := range w.filters {
		if match(f, "trust.ga.alice") || match(f, "trust.in.ga.alice") || match(f, "trust.in.home.alice") {
			t.Errorf("filter %s delivers a guest channel's object", f)
		}
	}
	m.noTrust.Store(true)
	if find("home", []string{"home"}) != nil {
		t.Error("a trust consumer while the carrier is off")
	}
}

// With a server: TRUST is made with the limits, an existing safe one is kept, an
// unsafe one (a longer age) is refused, and the carrier is on only with the stream.
func TestTheTrustStreamIsMadeAndAnUnsafeOneRefused(t *testing.T) {
	nc := embedded(t)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	if err := m.EnsureTrust(ctx); err != nil {
		t.Fatal(err)
	}
	if err := m.EnsureTrust(ctx); err != nil {
		t.Fatalf("a safe TRUST found again: %v", err)
	}
	js, _ := nc.JetStream()
	info, err := js.StreamInfo(TrustStream)
	if err != nil {
		t.Fatal(err)
	}
	c := info.Config
	if c.MaxAge != TrustMaxAge || c.MaxMsgsPerSubject != 32 || c.MaxMsgSize != 8192 || c.MaxBytes != 256<<20 ||
		c.Storage != nats.FileStorage || !slices.Equal(c.Subjects, []string{"trust.>"}) {
		t.Errorf("TRUST made with %+v", c)
	}
	c.MaxAge = 91 * 24 * time.Hour
	if _, err := js.UpdateStream(&c); err != nil {
		t.Fatal(err)
	}
	if err := m.EnsureTrust(ctx); !errors.Is(err, ErrUnsafeStream) {
		t.Fatalf("a TRUST of 91 days: %v", err)
	}
	// the starter: an unsafe stream at the first try refuses the start, and the carrier stays off
	if _, err := (TrustStarter{M: m, Try: time.Second, Wait: 100 * time.Millisecond}).Start(ctx); !errors.Is(err, ErrUnsafeStream) {
		t.Fatalf("the start with an unsafe TRUST: %v", err)
	}
	if m.TrustOn() {
		t.Error("the carrier is on with an unsafe TRUST")
	}
	c.MaxAge = 30 * 24 * time.Hour
	if _, err := js.UpdateStream(&c); err != nil {
		t.Fatal(err)
	}
	done, err := (TrustStarter{M: m, Try: time.Second, Wait: 100 * time.Millisecond}).Start(ctx)
	if err != nil {
		t.Fatalf("the start with a shorter TRUST: %v", err)
	}
	<-done
	if !m.TrustOn() {
		t.Error("the carrier is off with a safe TRUST")
	}
}

// The warning of #956's re-check: over three quarters of the stream's size a login says so, once
// in the throttle window, and below it nothing.
func TestAFullTrustStreamIsSaidAtALogin(t *testing.T) {
	nc := embedded(t)
	var logs strings.Builder
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", TrustMaxBytes: 20000,
		Log: slog.New(slog.NewTextHandler(&logs, &slog.HandlerOptions{Level: slog.LevelWarn}))})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	if err := m.EnsureTrust(ctx); err != nil {
		t.Fatal(err)
	}
	js, _ := nc.JetStream()
	m.warnTrustFill(ctx)
	if strings.Contains(logs.String(), "three quarters") {
		t.Fatalf("a warning for an empty stream: %s", logs.String())
	}
	body := []byte(strings.Repeat("x", 1000))
	for i := range 16 { // 16 KB of 20 KB
		if err := nc.Publish("trust.home.ann~k", append(body, byte(i))); err != nil { // no_ack: no PubAck
			t.Fatal(err)
		}
	}
	nc.Flush()
	for range 50 { // the stream has stored them
		if si, err := js.StreamInfo(TrustStream); err == nil && si.State.Bytes > 15000 {
			break
		}
		time.Sleep(50 * time.Millisecond)
	}
	m.warnTrustFill(ctx)
	m.warnTrustFill(ctx)
	if n := strings.Count(logs.String(), "over three quarters full"); n != 1 {
		t.Fatalf("%d warnings for a stream at 80 %%, want one: %s", n, logs.String())
	}
}

// A trust consumer a 0.122.0 login service made carries the invitees' filter too
// (<trust>.in.<home>.*). The agent's next credential leaves it with the home's own
// subject alone, so nothing published on the gone subject reaches a host any more.
func TestATrustConsumerOf0122LosesTheInviteesFilterAtTheNextCredential(t *testing.T) {
	nc := embedded(t)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
	if err := m.Reconcile(ctx, "agent-a", "alice", "alice", []string{"home"}, "home", nil); err != nil {
		t.Fatal(err)
	}
	js, _ := nc.JetStream()
	ci, err := js.ConsumerInfo(TrustStream, "agent-a_trust")
	if err != nil {
		t.Fatal(err)
	}
	old := ci.Config
	old.FilterSubject, old.FilterSubjects = "", []string{"trust.home.*", "trust.in.home.*"}
	if _, err := js.UpdateConsumer(TrustStream, &old); err != nil {
		t.Fatal(err)
	}
	if err := m.Reconcile(ctx, "agent-a", "alice", "alice", []string{"home"}, "home", nil); err != nil {
		t.Fatal(err)
	}
	ci, err = js.ConsumerInfo(TrustStream, "agent-a_trust")
	if err != nil {
		t.Fatal(err)
	}
	if got := filtersOf(ci.Config); !slices.Equal(got, []string{"trust.home.*"}) {
		t.Fatalf("the trust consumer's filters after the next credential: %v", got)
	}
}

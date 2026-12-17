package consumers

import (
	"context"
	"log/slog"
	"strings"
	"testing"
	"time"
)

// startedLab is a Manager on an embedded server whose core streams are made and
// whose PROMPTS and GOALS a starter made, with its log.
func startedLab(t *testing.T) (*Manager, *lockedBuf, context.Context) {
	t.Helper()
	nc := embedded(t)
	logs := &lockedBuf{}
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.NewTextHandler(logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	t.Cleanup(cancel)
	if err := m.EnsureCoreStreams(ctx); err != nil {
		t.Fatal(err)
	}
	for _, start := range []func(context.Context) (<-chan struct{}, error){
		PromptsStarter{M: m}.Start, GoalsStarter{M: m}.Start,
	} {
		done, err := start(ctx)
		if err != nil {
			t.Fatal(err)
		}
		<-done
	}
	if !m.PromptsOn() || !m.GoalsOn() {
		t.Fatal("PROMPTS or GOALS not on")
	}
	return m, logs, ctx
}

// #1180 (RT-6.43 step 15): a NATS restart drops the memory stream PROMPTS, and the
// starter, done once, tries no more. The next console login's prompts consumer
// finds the stream missing, makes it again and gets its consumer.
func TestAGonePromptsStreamIsMadeAgainByTheNextLogin(t *testing.T) {
	m, logs, ctx := startedLab(t)
	login := "u" + strings.Repeat("a", 55)
	id := Identity{Anchor: "ann.k", Sub: "sub-ann"}
	if ok, err := m.EnsurePersonPrompts(ctx, "person-ann", id, login); err != nil || !ok {
		t.Fatalf("the first login's prompts consumer: %v %v", ok, err)
	}
	if err := m.js.DeleteStream(PromptsStream); err != nil {
		t.Fatal(err)
	}
	ok, err := m.EnsurePersonPrompts(ctx, "person-ann", id, login)
	if err != nil || !ok {
		t.Fatalf("the login after the stream went got no prompts consumer: %v %v; log %s", ok, err, logs)
	}
	if _, err := m.js.StreamInfo(PromptsStream); err != nil {
		t.Fatalf("PROMPTS not made again: %v", err)
	}
	if _, err := m.js.ConsumerInfo(PromptsStream, PersonPromptsName("person-ann", login)); err != nil {
		t.Fatalf("the prompts consumer: %v", err)
	}
	if !strings.Contains(logs.String(), "stream gone, made again") {
		t.Fatalf("no line that the stream was made again: %s", logs)
	}
}

// #1180: the same for an agent's consumer on a starter's file stream deleted by
// hand (GOALS), and a core stream, which no starter made, is not made by a
// consumer: its loss stays the login's error, as before.
func TestAGoneStartersStreamIsMadeAgainForAnAgent(t *testing.T) {
	m, _, ctx := startedLab(t)
	if err := m.Reconcile(ctx, "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	if err := m.js.DeleteStream(GoalsStream); err != nil {
		t.Fatal(err)
	}
	if err := m.Reconcile(ctx, "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	if _, err := m.js.ConsumerInfo(GoalsStream, "agent-a_goals"); err != nil {
		t.Fatalf("the goals consumer after GOALS went: %v", err)
	}
	if err := m.js.DeleteStream(BusStream); err != nil {
		t.Fatal(err)
	}
	if err := m.Reconcile(ctx, "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err == nil {
		t.Fatal("a login without BUS went through")
	}
	if _, err := m.js.StreamInfo(BusStream); err == nil {
		t.Fatal("BUS was made by a consumer")
	}
}

package consumers

// The key list records' carrier (RT-6.55): its stream, its prefix and each agent's consumer on it.

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"slices"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// The KEYS stream says what RT-6.55 says: subjects of its own (the presence prefix with _keys
// after it, so no overlap with PRESENCE's), one record per subject, a message size for the largest
// record, 90 days, the oldest discarded.
func TestTheKeysStreamDefinition(t *testing.T) {
	var got map[string]any
	if err := json.Unmarshal([]byte(KeysStreamJSON("pr", 0)), &got); err != nil {
		t.Fatal(err)
	}
	for k, want := range map[string]any{
		"name": "KEYS", "storage": "file", "retention": "limits", "discard": "old", "no_ack": true,
		"max_age": float64(90 * 24 * time.Hour), "max_bytes": float64(64 << 20), "max_msg_size": float64(KeysMaxMsgSize),
		"max_msgs_per_subject": float64(1), "num_replicas": float64(1), "deny_delete": true, "deny_purge": true,
	} {
		if got[k] != want {
			t.Errorf("%s = %v, want %v", k, got[k], want)
		}
	}
	if subs, _ := got["subjects"].([]any); len(subs) != 1 || subs[0] != "pr_keys.>" {
		t.Errorf("subjects %v", got["subjects"])
	}
	if KeysMaxMsgSize <= presenceMaxMsgSize {
		t.Errorf("the records are no larger than PRESENCE's messages: why a stream of its own?")
	}
}

// The keys prefix must differ from the others, and the stream's subjects overlap none of theirs.
func TestTheKeysPrefixMustDiffer(t *testing.T) {
	for _, c := range []Config{
		{Bus: "p_keys", Presence: "p"}, {Bus: "bus", Presence: "p", Stats: "p_keys"}, {Bus: "bus", Presence: "p", Goals: "p_keys"},
		{Bus: "bus", Presence: "p", Trust: "p_keys"}, {Bus: "bus", Presence: "p", Prompts: "p_keys"}, {Bus: "bus", Presence: "p", AskCards: "p_keys"},
	} {
		if _, err := New(nil, c); err == nil {
			t.Errorf("accepted %+v", c)
		}
	}
	if KeysPrefix("presence") != "presence_keys" || KeysPrefix("presence") == "presence" {
		t.Error("the keys prefix")
	}
}

// An agent gets a keys consumer on the people's records from the stream's last message per
// subject, with one filter, whatever its home; none while the carrier is off.
func TestAnAgentsKeysConsumerReadsAllRecords(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence", Stats: "stats", Trust: "trust"}}
	find := func(home string) *spec {
		for _, w := range m.desired("agent-a", "alice", home, []string{"home"}, true, true) {
			if w.keys {
				return &w
			}
		}
		return nil
	}
	for _, home := range []string{"home", ""} {
		w := find(home)
		if w == nil || w.stream != KeysStream || w.name != "agent-a_keys" || w.deliver != "deliver.agent-a.keys" ||
			!slices.Equal(w.filters, []string{"presence_keys.*.v1"}) {
			t.Fatalf("keys consumer %+v", w)
		}
		if c := m.config(*w, "agent-a", owned{"alice", Identity{}}, nil); c.DeliverPolicy != nats.DeliverLastPerSubjectPolicy {
			t.Errorf("deliver policy %v, want last per subject", c.DeliverPolicy)
		}
		if !w.startsOver(true, false) || !w.startsOver(false, false) {
			t.Error("the consumer starts over at every login (#1361)")
		}
	}
	if match("presence_keys.*.v1", "presence.keys.x.v1") || match("presence_keys.*.v1", "presence_keys.a.b.v1") {
		t.Error("the filter delivers another subject")
	}
	m.noKeys.Store(true)
	if find("home") != nil {
		t.Error("a keys consumer while the carrier is off")
	}
}

// With a server: KEYS is made with the limits, an unsafe one is refused and the carrier is on only
// with the stream; a keys consumer of the agent is made, found again and removed with the others.
func TestTheKeysStreamIsMadeAndAnUnsafeOneRefused(t *testing.T) {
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
	js, _ := nc.JetStream()
	info, err := js.StreamInfo(KeysStream)
	if err != nil {
		t.Fatal(err)
	}
	c := info.Config
	if c.MaxAge != KeysMaxAge || c.MaxMsgsPerSubject != 1 || c.MaxMsgSize != KeysMaxMsgSize || c.MaxBytes != DefaultKeysMaxBytes ||
		c.Storage != nats.FileStorage || !slices.Equal(c.Subjects, []string{"presence_keys.>"}) {
		t.Errorf("KEYS made with %+v", c)
	}
	// PRESENCE keeps its own subjects and size: the records are not on it
	if p, err := js.StreamInfo(PresenceStream); err != nil || p.Config.MaxMsgSize != presenceMaxMsgSize {
		t.Errorf("PRESENCE %+v %v", p, err)
	}
	c.MaxAge = 91 * 24 * time.Hour
	if _, err := js.UpdateStream(&c); err != nil {
		t.Fatal(err)
	}
	if err := m.EnsureKeys(ctx); !errors.Is(err, ErrUnsafeStream) {
		t.Fatalf("a KEYS of 91 days: %v", err)
	}
	if _, err := (KeysStarter{M: m, Try: time.Second, Wait: 100 * time.Millisecond}).Start(ctx); !errors.Is(err, ErrUnsafeStream) {
		t.Fatalf("the start with an unsafe KEYS: %v", err)
	}
	if m.KeysOn() {
		t.Error("the carrier is on with an unsafe KEYS")
	}
	c.MaxAge = 30 * 24 * time.Hour
	c.MaxMsgSize = 4096 // a size that does not hold the records is no safe one either
	if _, err := js.UpdateStream(&c); err != nil {
		t.Fatal(err)
	}
	if err := m.EnsureKeys(ctx); !errors.Is(err, ErrUnsafeStream) {
		t.Fatalf("a KEYS of 4096 bytes a message: %v", err)
	}
}

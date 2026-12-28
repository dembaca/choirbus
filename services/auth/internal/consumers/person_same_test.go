package consumers

import (
	"context"
	"log/slog"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/notices"
)

// #1830: each of these settings alone makes a person's consumer another one.
func TestSamePersonComparesReplayHeadersRateAndStart(t *testing.T) {
	start := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	config := func() nats.ConsumerConfig {
		at := start // its own pointer: the instant counts
		return nats.ConsumerConfig{AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverByStartTimePolicy, OptStartTime: &at}
	}
	if !samePerson(config(), config()) {
		t.Fatal("equal configs differ")
	}
	later, earlier := start.Add(time.Second), start.Add(-time.Hour)
	for name, c := range map[string]struct {
		edit func(*nats.ConsumerConfig)
		same bool
	}{
		"replay policy":                {func(h *nats.ConsumerConfig) { h.ReplayPolicy = nats.ReplayOriginalPolicy }, false},
		"headers only":                 {func(h *nats.ConsumerConfig) { h.HeadersOnly = true }, false},
		"rate limit":                   {func(h *nats.ConsumerConfig) { h.RateLimit = 1024 }, false},
		"starts later than wanted":     {func(h *nats.ConsumerConfig) { h.OptStartTime = &later }, false},
		"no start time":                {func(h *nats.ConsumerConfig) { h.OptStartTime = nil }, false},
		"made at an earlier login":     {func(h *nats.ConsumerConfig) { h.OptStartTime = &earlier }, true},
		"the same instant, other zone": {func(h *nats.ConsumerConfig) { at := start.In(time.FixedZone("x", 3600)); h.OptStartTime = &at }, true},
	} {
		have := config()
		c.edit(&have)
		if got := samePerson(have, config()); got != c.same {
			t.Errorf("%s: same %v, want %v", name, got, c.same)
		}
	}
}

// #1830: the server's answer for a consumer the login service made compares as the same at the
// next login, later by the clock, so each of a person's consumers is kept.
func TestAnUnchangedPersonConsumerIsKeptAtTheNextLogin(t *testing.T) {
	nc := embedded(t)
	logs := &lockedBuf{}
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Stats: "stats", Log: slog.New(slog.NewTextHandler(logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	if err := m.EnsureCoreStreams(ctx); err != nil {
		t.Fatal(err)
	}
	for _, start := range []func(context.Context) (<-chan struct{}, error){
		PromptsStarter{M: m}.Start, GoalsStarter{M: m}.Start, AskCardsStarter{M: m}.Start,
	} {
		done, err := start(ctx)
		if err != nil {
			t.Fatal(err)
		}
		<-done
	}
	if _, err := m.js.CreateKeyValue(&nats.KeyValueConfig{Bucket: notices.Bucket}); err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	m.cfg.Now = func() time.Time { return now }
	login := "u" + strings.Repeat("a", 55)
	id := Identity{Anchor: "ann.k", Sub: "sub-ann"}
	issue := func() {
		t.Helper()
		if err := m.EnsurePerson(ctx, "person-ann", id, login, []string{"dev"}, 5); err != nil {
			t.Fatal(err)
		}
		if ok, err := m.EnsurePersonGoals(ctx, "person-ann", id, login, []string{"dev"}); err != nil || !ok {
			t.Fatalf("goals: %v %v", ok, err)
		}
		if ok, err := m.EnsurePersonPrompts(ctx, "person-ann", id, login); err != nil || !ok {
			t.Fatalf("prompts: %v %v", ok, err)
		}
		if ok, err := m.EnsurePersonAskCards(ctx, "person-ann", id, login, []string{"dev"}); err != nil || !ok {
			t.Fatalf("askcards: %v %v", ok, err)
		}
	}
	presName, statsName := PersonConsumerNames("person-ann", login)
	consumers := map[string]string{presName: PresenceStream, statsName: StatsStream,
		PersonGoalsName("person-ann", login): GoalsStream, PersonPromptsName("person-ann", login): PromptsStream,
		PersonNoticesName("person-ann", login): notices.Stream, PersonAskCardsName("person-ann", login): AskCardsStream}
	made := func() map[string]time.Time {
		t.Helper()
		out := map[string]time.Time{}
		for name, stream := range consumers {
			ci, err := m.js.ConsumerInfo(stream, name)
			if err != nil {
				t.Fatalf("%s: %v", name, err)
			}
			out[name] = ci.Created
		}
		return out
	}
	issue()
	first := made()
	now = now.Add(time.Hour)
	issue()
	for name, at := range made() {
		if !at.Equal(first[name]) {
			t.Errorf("%s was made anew; log %s", name, logs)
		}
	}
	if strings.Contains(logs.String(), "made anew") {
		t.Errorf("an unchanged consumer was made anew: %s", logs)
	}
}

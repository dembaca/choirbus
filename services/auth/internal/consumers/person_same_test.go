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

// personLab is a manager on a server of its own with every stream a person's consumers read,
// and its log.
func personLab(t *testing.T, ctx context.Context) (*Manager, *lockedBuf) {
	t.Helper()
	logs := &lockedBuf{}
	m, err := New(embedded(t), Config{Bus: "bus", Presence: "presence", Stats: "stats", Log: slog.New(slog.NewTextHandler(logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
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
	return m, logs
}

// annsLogin makes the consumers of one login of person-ann in the home dev.
func annsLogin(t *testing.T, ctx context.Context, m *Manager, login string) {
	t.Helper()
	id := Identity{Anchor: "ann.k", Sub: "sub-ann"}
	if err := m.EnsurePerson(ctx, "person-ann", id, login, []string{"dev"}, 5); err != nil {
		t.Fatal(err)
	}
	made := func(what string, ok bool, err error) {
		t.Helper()
		if err != nil || !ok {
			t.Fatalf("%s: %v %v", what, ok, err)
		}
	}
	ok, err := m.EnsurePersonGoals(ctx, "person-ann", id, login, []string{"dev"})
	made("goals", ok, err)
	ok, err = m.EnsurePersonPrompts(ctx, "person-ann", id, login)
	made("prompts", ok, err)
	ok, err = m.EnsurePersonAskCards(ctx, "person-ann", id, login, []string{"dev"})
	made("askcards", ok, err)
}

// annsCreated is when each consumer of the login was made, by its name.
func annsCreated(t *testing.T, m *Manager, login string) map[string]time.Time {
	t.Helper()
	presName, statsName := PersonConsumerNames("person-ann", login)
	out := map[string]time.Time{}
	for name, stream := range map[string]string{presName: PresenceStream, statsName: StatsStream,
		PersonGoalsName("person-ann", login): GoalsStream, PersonPromptsName("person-ann", login): PromptsStream,
		PersonNoticesName("person-ann", login): notices.Stream, PersonAskCardsName("person-ann", login): AskCardsStream} {
		ci, err := m.js.ConsumerInfo(stream, name)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		out[name] = ci.Created
	}
	return out
}

// #1830: the server's answer for a consumer the login service made compares as the same at the
// next login, later by the clock, so each of a person's consumers is kept.
func TestAnUnchangedPersonConsumerIsKeptAtTheNextLogin(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	m, logs := personLab(t, ctx)
	now := time.Now()
	m.cfg.Now = func() time.Time { return now }
	login := "u" + strings.Repeat("a", 55)
	annsLogin(t, ctx, m, login)
	first := annsCreated(t, m, login)
	now = now.Add(time.Hour)
	annsLogin(t, ctx, m, login)
	for name, at := range annsCreated(t, m, login) {
		if !at.Equal(first[name]) {
			t.Errorf("%s was made anew; log %s", name, logs)
		}
	}
	if strings.Contains(logs.String(), "made anew") {
		t.Errorf("an unchanged consumer was made anew: %s", logs)
	}
}

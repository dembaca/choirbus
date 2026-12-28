package consumers

import (
	"context"
	"log/slog"
	"maps"
	"testing"
)

// #1363 (RT-6.35 step 3): the people's since key counts for a channel of the credential only, and
// a key this service does not know is ignored, never a refusal: what an older service does with
// "@hu.<channel>".
func TestThePeoplesSinceKeyCountsForAGrantedChannel1363(t *testing.T) {
	m := &Manager{log: slog.New(slog.DiscardHandler)}
	got := m.startsOf("a1", map[string]uint64{"home": 4, SinceHu + "home": 5, SinceHu + "other": 6,
		"@later.home": 7, SinceDM: 8}, map[string]bool{"home": true})
	want := map[string]uint64{"home": 4, SinceHu + "home": 5, SinceDM: 8}
	if !maps.Equal(got, want) {
		t.Fatalf("starts %v, want %v", got, want)
	}
}

// Each consumer's since key: the channel's agents by the channel, its people by SinceHu and the
// channel, the direct messages by SinceDM, the others none.
func TestTheSinceKeyOfEachConsumer1363(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence"}}
	keys := map[string]string{}
	for _, w := range m.desired("a1", "ann", "home", []string{"home"}, false, true) {
		keys[w.name] = w.sinceKey()
	}
	want := map[string]string{"a1_ch_home": "home", "a1_hu_home": "@hu.home", "a1_dm": "@dm", "a1_presence": ""}
	for name, key := range want {
		if keys[name] != key {
			t.Errorf("%s: since key %q, want %q", name, keys[name], key)
		}
	}
}

// AfterLoss marks a login after a lost connection only: not lost, the context is the caller's.
func TestAfterLossMarksOnlyALostConnection1363(t *testing.T) {
	ctx := context.Background()
	if AfterLoss(ctx, false) != ctx || lostOf(AfterLoss(ctx, false)) {
		t.Fatal("a login without lost is marked")
	}
	if !lostOf(AfterLoss(ctx, true)) {
		t.Fatal("a login after a lost connection is not marked")
	}
}

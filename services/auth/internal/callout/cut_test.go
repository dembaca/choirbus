package callout

// A truncated people stream in the channel record (RT-6.65, #1524): a hello with "cuts": true
// gets the people channels whose start the stream no longer holds as the record's "cut", [] when
// none moved; a hello without it gets the record as before, with no "cut" key (an older host
// decodes the record strictly).

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// cutLab is a consumer lab whose channel record is caught by a fake attester.
func cutLab(t *testing.T) (*cl, *fakeAttester) {
	t.Helper()
	c := newConsumerLab(t, func(cfg *consumers.Config) { cfg.BusMaxBytes = 4 << 10 }) // BUS drops its oldest
	c.setup()
	f := &fakeAttester{}
	c.svc.SetAttester(f)
	c.svc.channels = chatIDsChannels{c.svc.channels}
	return c, f
}

// lastChannelRecord is the newest channel record f caught, as raw JSON keys.
func lastChannelRecord(t *testing.T, f *fakeAttester) map[string]json.RawMessage {
	t.Helper()
	f.mu.Lock()
	defer f.mu.Unlock()
	for i := len(f.got) - 1; i >= 0; i-- {
		if strings.Contains(f.got[i].subject, ".directory.") {
			var r map[string]json.RawMessage
			if err := json.Unmarshal(f.got[i].body, &r); err != nil {
				t.Fatal(err)
			}
			return r
		}
	}
	t.Fatal("no channel record was published")
	return nil
}

// cutOfRecord is the record's "cut" and whether it has the key.
func cutOfRecord(t *testing.T, r map[string]json.RawMessage) ([]string, bool) {
	t.Helper()
	raw, ok := r["cut"]
	if !ok {
		return nil, false
	}
	var cut []string
	if err := json.Unmarshal(raw, &cut); err != nil || cut == nil {
		t.Fatalf("cut is no list: %s (%v)", raw, err)
	}
	return cut, true
}

// truncated stores people's events in home until BUS (4 KiB) has dropped its oldest, and
// returns the stream's first sequence, at least 3.
func (c *cl) truncated(t *testing.T) uint64 {
	t.Helper()
	body := strings.Repeat("x", 1000)
	for range 8 {
		c.publish("bus.hu.home.alice", body)
	}
	si, err := c.js.StreamInfo("BUS")
	if err != nil {
		t.Fatal(err)
	}
	if si.State.FirstSeq < 3 {
		t.Fatalf("BUS was not truncated: %+v", si.State)
	}
	return si.State.FirstSeq
}

// RT-6.65 step 2: a people start below the stream's first message is reported in cut; a start
// the stream still holds is not, and a hello without a position for the people reports [].
func TestAPeopleStartBelowTheFirstMessageIsInTheRecordsCut(t *testing.T) {
	c, f := cutLab(t)
	first := c.truncated(t)
	since := map[string]uint64{consumers.SinceHu + "home": first - 2, consumers.SincePresence: 1}
	if _, err := c.login("bob", newHost(), Hello{Home: "home", Since: since, Cuts: true}); err != nil {
		t.Fatal(err)
	}
	if cut, ok := cutOfRecord(t, lastChannelRecord(t, f)); !ok || !slices.Equal(cut, []string{"home"}) {
		t.Fatalf("a truncated people stream: cut %v (key %v), want [home]", cut, ok)
	}
	// The start the stream still holds (its first message): nothing moved.
	since[consumers.SinceHu+"home"] = first - 1
	if _, err := c.login("bob", newHost(), Hello{Home: "home", Since: since, Cuts: true}); err != nil {
		t.Fatal(err)
	}
	if cut, ok := cutOfRecord(t, lastChannelRecord(t, f)); !ok || len(cut) != 0 {
		t.Fatalf("a start the stream holds: cut %v (key %v), want []", cut, ok)
	}
	// No position for the people at all: [].
	if _, err := c.login("bob", newHost(), Hello{Home: "home", Cuts: true}); err != nil {
		t.Fatal(err)
	}
	if cut, ok := cutOfRecord(t, lastChannelRecord(t, f)); !ok || len(cut) != 0 {
		t.Fatalf("no people position: cut %v (key %v), want []", cut, ok)
	}
}

// RT-6.65 step 2, older hosts: a hello without "cuts" gets the record unchanged, with no cut key,
// even when the people's start moved.
func TestAHelloWithoutCutsGetsTheRecordWithoutCut(t *testing.T) {
	c, f := cutLab(t)
	first := c.truncated(t)
	since := map[string]uint64{consumers.SinceHu + "home": first - 2, consumers.SincePresence: 1}
	if _, err := c.login("bob", newHost(), Hello{Home: "home", Since: since}); err != nil {
		t.Fatal(err)
	}
	r := lastChannelRecord(t, f)
	if _, ok := r["cut"]; ok {
		t.Fatalf("a hello without cuts got a cut: %v", r)
	}
	keys := make([]string, 0, len(r))
	for k := range r {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	if want := []string{"agent", "channels", "exp", "iat", "v"}; !slices.Equal(keys, want) {
		t.Fatalf("the record's keys %v, want %v", keys, want)
	}
}

package callout

// A truncated people stream in the channel record (RT-6.65, #1524): a hello with "cuts": "<id>"
// gets the record's "cut": {"for": "<id>", "channels": [...]}, the people channels whose start the
// stream no longer holds, [] when none moved; a hello without it, or with an invalid id, gets the
// record as before, with no "cut" key (an older host decodes the record strictly).

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

const (
	cutIDA = "a1b2c3d4e5f6a7b8"
	cutIDB = "zz00yy11xx22ww33vv44"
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
func cutOfRecord(t *testing.T, r map[string]json.RawMessage) (RecordCut, bool) {
	t.Helper()
	raw, ok := r["cut"]
	if !ok {
		return RecordCut{}, false
	}
	var cut RecordCut
	if err := json.Unmarshal(raw, &cut); err != nil || cut.Channels == nil {
		t.Fatalf("cut is no {for, channels}: %s (%v)", raw, err)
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

// loginWith logs a new host of bob in with since and the raw "cuts" and returns the newest record.
func (c *cl) loginWith(t *testing.T, f *fakeAttester, cuts string, since map[string]uint64) map[string]json.RawMessage {
	t.Helper()
	if _, err := c.login("bob", newHost(), Hello{Home: "home", Since: since, Cuts: json.RawMessage(cuts)}); err != nil {
		t.Fatalf("login with cuts %s: %v", cuts, err)
	}
	return lastChannelRecord(t, f)
}

// loginCut logs a new host of bob in with since and "cuts": id and returns the record's cut.
func (c *cl) loginCut(t *testing.T, f *fakeAttester, id string, since map[string]uint64) (RecordCut, bool) {
	t.Helper()
	return cutOfRecord(t, c.loginWith(t, f, `"`+id+`"`, since))
}

// wantCut fails unless the record's cut is for id with exactly chans.
func wantCut(t *testing.T, got RecordCut, ok bool, want RecordCut) {
	t.Helper()
	if !ok {
		t.Fatalf("no cut key, want %+v", want)
	}
	if got.For != want.For {
		t.Fatalf("cut for %q, want %q", got.For, want.For)
	}
	if !slices.Equal(got.Channels, want.Channels) {
		t.Fatalf("cut channels %v, want %v", got.Channels, want.Channels)
	}
}

// RT-6.65 step 2: a people start below the stream's first message is reported in cut, for the
// hello's id; a start the stream still holds is not, and a hello without a people position gets [].
func TestAPeopleStartBelowTheFirstMessageIsInTheRecordsCut(t *testing.T) {
	c, f := cutLab(t)
	first := c.truncated(t)
	got, ok := c.loginCut(t, f, cutIDA, map[string]uint64{consumers.SinceHu + "home": first - 2})
	wantCut(t, got, ok, RecordCut{For: cutIDA, Channels: []string{"home"}})
	// The start the stream still holds (its first message): nothing moved.
	got, ok = c.loginCut(t, f, cutIDB, map[string]uint64{consumers.SinceHu + "home": first - 1})
	wantCut(t, got, ok, RecordCut{For: cutIDB, Channels: []string{}})
	// No position for the people at all: [].
	got, ok = c.loginCut(t, f, cutIDA, nil)
	wantCut(t, got, ok, RecordCut{For: cutIDA, Channels: []string{}})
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

// RT-6.65 step 2: an invalid id (wrong type, length or characters) counts as none: the login
// succeeds and its record has no cut key.
func TestAnInvalidCutsIDGivesNoCutAndTheLoginSucceeds(t *testing.T) {
	c, f := cutLab(t)
	first := c.truncated(t)
	since := map[string]uint64{consumers.SinceHu + "home": first - 2}
	for _, cuts := range []string{`true`, `1234567890123456`, `null`, `{"id":"a1b2c3d4e5f6a7b8"}`,
		`"a1b2c3d4e5f6a7b"`, `"` + strings.Repeat("a", 65) + `"`, `"A1B2C3D4E5F6A7B8"`, `"a1b2c3d4-e5f6a7b8"`, `""`} {
		if _, ok := c.loginWith(t, f, cuts, since)["cut"]; ok {
			t.Fatalf("cuts %s got a cut key", cuts)
		}
	}
	// The bounds themselves are valid.
	for _, id := range []string{strings.Repeat("a", 16), strings.Repeat("9", 64)} {
		got, ok := c.loginCut(t, f, id, since)
		wantCut(t, got, ok, RecordCut{For: id, Channels: []string{"home"}})
	}
}

// RT-6.65 step 3: when this login's record cannot be published, the login still succeeds and the
// record left behind is an earlier login's, whose cut is [] for another id: the host, finding its
// own id not in it, does not read it as a whole backlog.
func TestAFailedPublishLeavesTheEarlierLoginsCutForItsOwnID(t *testing.T) {
	c, f := cutLab(t)
	first := c.truncated(t)
	got, ok := c.loginCut(t, f, cutIDA, nil)
	wantCut(t, got, ok, RecordCut{For: cutIDA, Channels: []string{}})
	f.mu.Lock()
	f.failOn = ".directory."
	f.mu.Unlock()
	if _, err := c.login("bob", newHost(), Hello{Home: "home", Cuts: json.RawMessage(`"` + cutIDB + `"`),
		Since: map[string]uint64{consumers.SinceHu + "home": first - 2}}); err != nil {
		t.Fatalf("a failed record publish refused the login: %v", err)
	}
	got, ok = cutOfRecord(t, lastChannelRecord(t, f))
	wantCut(t, got, ok, RecordCut{For: cutIDA, Channels: []string{}})
	if got.For == cutIDB {
		t.Fatal("the record left behind names the new login's id")
	}
}

// RT-6.65 step 2: the cut is read from each login's own since, not kept from the login that made
// the consumer anew. A host whose login failed after the restart (the record or the reply was
// lost) asks again with the same people position and a new id, and that login names the channel
// again, although the consumer was already made at the stream's first message.
func TestASecondLoginWithTheSamePositionNamesTheCutAgain(t *testing.T) {
	c, f := cutLab(t)
	first := c.truncated(t)
	since := map[string]uint64{consumers.SinceHu + "home": first - 2}
	got, ok := c.loginCut(t, f, cutIDA, since)
	wantCut(t, got, ok, RecordCut{For: cutIDA, Channels: []string{"home"}})
	got, ok = c.loginCut(t, f, cutIDB, since)
	wantCut(t, got, ok, RecordCut{For: cutIDB, Channels: []string{"home"}})
}

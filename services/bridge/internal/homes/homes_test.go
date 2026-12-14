package homes

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"reflect"
	"strings"
	"testing"
	"time"
)

const mmID = "abcdefghij0123456789abcdef" // 26 lower-case letters and digits

func quiet() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func rec(channel, state string, bound bool, id string) Record {
	r := Record{V: 1, Channel: channel, State: state, Bindings: map[string]string{}, ChatIDs: map[string]string{}}
	if bound {
		r.Bindings[Product] = channel
	}
	if id != "" {
		r.ChatIDs[Product] = id
	}
	return r
}

func TestSubject(t *testing.T) {
	if ch, ok := Subject("presence.home.web-app.v1"); !ok || ch != "web-app" {
		t.Fatalf("got %q %v", ch, ok)
	}
	for _, s := range []string{
		"other.home.web-app.v1", "presence.home.web-app.v2", "presence.home.web.app.v1",
		"presence.home.Web.v1", "presence.home.-web.v1", "presence.home.v1",
	} {
		if ch, ok := Subject(s); ok {
			t.Errorf("%q accepted as %q", s, ch)
		}
	}
}

func TestDecode(t *testing.T) {
	good := `{"v":1,"channel":"web-app","state":"active","bindings":{"mattermost":"web-app"},"chat_ids":{"mattermost":"` + mmID + `"},"by":"","why":"","at":0,"public":false,"iat":1765300000}`
	r, err := Decode([]byte(good), "web-app")
	if err != nil {
		t.Fatal(err)
	}
	if !r.Bound() || r.ChatID() != mmID || r.ChatName() != "web-app" || r.IAT != 1765300000 {
		t.Fatalf("record %+v", r)
	}
	bad := map[string]struct{ data, channel string }{
		"v 2":           {strings.Replace(good, `"v":1`, `"v":2`, 1), "web-app"},
		"other channel": {good, "other"},
		"state":         {strings.Replace(good, `"active"`, `"gone"`, 1), "web-app"},
		"short id":      {strings.Replace(good, mmID, "abc", 1), "web-app"},
		"upper id":      {strings.Replace(good, mmID, strings.ToUpper(mmID), 1), "web-app"},
		"not json":      {"nope", "web-app"},
	}
	for name, c := range bad {
		if _, err := Decode([]byte(c.data), c.channel); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestDirectory(t *testing.T) {
	s := Directory(nil)
	if len(s.List()) != 0 || s.CaughtUp() || s.IsPinned() {
		t.Fatal("not empty at the start")
	}
	s.Begin()
	s.Observe(rec("a", Active, true, mmID))
	s.Observe(rec("noid", Active, true, ""))
	s.Observe(rec("halted", Halted, true, mmID))
	s.Observe(rec("retired", Retired, true, mmID))
	s.Observe(rec("unbound", Active, false, mmID))
	s.Commit()
	if got := s.List(); !reflect.DeepEqual(got, []string{"a"}) {
		t.Fatalf("List %v", got)
	}
	if !s.Has("a") || s.Has("noid") || s.Has("halted") || s.Has("retired") || s.Has("unbound") {
		t.Fatal("Has")
	}
	if !s.CaughtUp() {
		t.Fatal("not caught up")
	}
	id, err := s.ChannelID(context.Background(), "a")
	if err != nil || id != mmID {
		t.Fatalf("ChannelID %q %v", id, err)
	}
	for _, h := range []string{"noid", "halted", "retired", "unbound", "nobody"} {
		if _, err := s.ChannelID(context.Background(), h); err == nil {
			t.Errorf("ChannelID of %s: no error", h)
		}
	}
	if _, ok := s.Record("halted"); !ok {
		t.Error("Record of halted")
	}
	if len(s.Records()) != 5 {
		t.Errorf("Records %d", len(s.Records()))
	}
}

func TestReplayKeepsTheSetUntilCommit(t *testing.T) {
	s := Directory(nil)
	s.Begin()
	s.Observe(rec("a", Active, true, mmID))
	s.Observe(rec("b", Active, true, mmID))
	s.Commit()
	if got := s.List(); !reflect.DeepEqual(got, []string{"a", "b"}) {
		t.Fatalf("List %v", got)
	}
	s.Begin()
	s.Observe(rec("a", Active, true, mmID))
	if got := s.List(); !reflect.DeepEqual(got, []string{"a", "b"}) {
		t.Fatalf("during replay %v", got)
	}
	s.Commit()
	// merged, never dropped: a record aged out of the stream keeps its home
	if got := s.List(); !reflect.DeepEqual(got, []string{"a", "b"}) {
		t.Fatalf("after commit %v", got)
	}
	s.Begin()
	s.Observe(rec("b", Halted, true, mmID))
	s.Commit()
	if got := s.List(); !reflect.DeepEqual(got, []string{"a"}) {
		t.Fatalf("after a replay naming b halted %v", got)
	}
}

func TestPinned(t *testing.T) {
	calls := 0
	var lookupErr error
	answer := ""
	lookup := func(context.Context, string) (string, error) {
		calls++
		if answer != "" {
			return answer, lookupErr
		}
		return "found-" + string(rune('0'+calls)), lookupErr
	}
	s := Pinned([]string{"a", "b"}, lookup)
	if len(s.List()) != 0 {
		t.Fatalf("carried before the records were read: %v", s.List())
	}
	s.Begin()
	s.Commit()
	if !s.IsPinned() || !reflect.DeepEqual(s.List(), []string{"a", "b"}) {
		t.Fatalf("List %v", s.List())
	}
	ctx := context.Background()
	lookupErr = errors.New("boom")
	if _, err := s.ChannelID(ctx, "a"); err == nil || calls != 1 {
		t.Fatalf("err %v calls %d", err, calls)
	}
	lookupErr = nil
	id1, err := s.ChannelID(ctx, "a")
	if err != nil || calls != 2 {
		t.Fatalf("id %q err %v calls %d (error must not be cached)", id1, err, calls)
	}
	id2, _ := s.ChannelID(ctx, "a")
	if id2 != id1 || calls != 2 {
		t.Fatalf("not cached: %q %q calls %d", id1, id2, calls)
	}
	// a record for a: active, bound, with an id -> the record's id, checked once
	// against the channel of the binding's name
	s.Observe(rec("a", Active, true, mmID))
	if _, err := s.ChannelID(ctx, "a"); err == nil || calls != 3 {
		t.Fatalf("a mismatching id passed: err %v calls %d", err, calls)
	}
	answer = mmID
	if id, err := s.ChannelID(ctx, "a"); err != nil || id != mmID || calls != 4 {
		t.Fatalf("id %q err %v calls %d", id, err, calls)
	}
	if id, err := s.ChannelID(ctx, "a"); err != nil || id != mmID || calls != 4 {
		t.Fatalf("the check not kept: id %q err %v calls %d", id, err, calls)
	}
	// halted takes a away
	s.Observe(rec("a", Halted, true, mmID))
	if s.Has("a") || !reflect.DeepEqual(s.List(), []string{"b"}) {
		t.Fatalf("List %v", s.List())
	}
	// a home not pinned is not added
	s.Observe(rec("c", Active, true, mmID))
	if s.Has("c") || !reflect.DeepEqual(s.List(), []string{"b"}) {
		t.Fatalf("List %v", s.List())
	}
}

func TestFixedAndNil(t *testing.T) {
	s := Fixed("x")
	if !s.Has("x") {
		t.Fatal("Has")
	}
	if _, err := s.ChannelID(context.Background(), "x"); err == nil {
		t.Fatal("ChannelID without lookup: no error")
	}
	var n *Set
	if n.List() != nil || n.Has("x") || n.CaughtUp() || n.IsPinned() {
		t.Fatal("nil set carries something")
	}
	if _, err := n.ChannelID(context.Background(), "x"); err == nil {
		t.Fatal("nil ChannelID: no error")
	}
}

func signalled(c <-chan struct{}) bool {
	select {
	case <-c:
		return true
	case <-time.After(20 * time.Millisecond):
		return false
	}
}

func TestWatch(t *testing.T) {
	s := Directory(nil)
	w := s.Watch()
	s.Begin()
	s.Observe(rec("a", Active, true, mmID))
	if signalled(w) {
		t.Fatal("signalled by an Observe inside a replay")
	}
	s.Commit()
	if !signalled(w) {
		t.Fatal("not signalled by Commit")
	}
	s.Observe(rec("b", Active, true, mmID))
	if !signalled(w) {
		t.Fatal("not signalled by an Observe outside a replay")
	}
}

func TestSinkTake(t *testing.T) {
	s := Directory(nil)
	k := Sink{Set: s, Log: quiet()}
	s.Begin()
	s.Commit()
	good := `{"v":1,"channel":"a","state":"active","bindings":{"mattermost":"a"},"chat_ids":{"mattermost":"` + mmID + `"}}`
	k.Take("presence.home.a.v1", []byte(good), time.Now())
	if !s.Has("a") {
		t.Fatal("a not carried")
	}
	k.Take("presence.other.a.v1", []byte("junk"), time.Now())
	if !s.Has("a") {
		t.Fatal("a foreign subject changed the set")
	}
	k.Take("presence.home.a.v1", []byte("junk"), time.Now())
	if s.Has("a") {
		t.Fatal("a still carried on a record that does not decode")
	}
	if _, ok := s.Record("a"); ok {
		t.Fatal("record kept")
	}
}

func TestDecodeIsStrict(t *testing.T) {
	good := `{"v":1,"channel":"a","state":"halted","by":"owner","why":"w","at":5,"public":false,` +
		`"bindings":{"mattermost":"a"},"chat_ids":{},"iat":9}`
	if _, err := Decode([]byte(good), "a"); err != nil {
		t.Fatal(err)
	}
	for name, data := range map[string]string{
		"unknown key":   strings.Replace(good, `"iat":9`, `"iat":9,"extra":1`, 1),
		"key's case":    strings.Replace(good, `"state"`, `"State"`, 1),
		"by":            strings.Replace(good, `"owner"`, `"someone"`, 1),
		"long why":      strings.Replace(good, `"why":"w"`, `"why":"`+strings.Repeat("x", 201)+`"`, 1),
		"negative at":   strings.Replace(good, `"at":5`, `"at":-1`, 1),
		"wrong type":    strings.Replace(good, `"at":5`, `"at":"5"`, 1),
		"not an object": `[1]`,
	} {
		if _, err := Decode([]byte(data), "a"); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if _, err := Decode([]byte(strings.Replace(good, `"why":"w"`, `"why":"`+strings.Repeat("ä", 200)+`"`, 1)), "a"); err != nil {
		t.Errorf("200 characters refused: %v", err)
	}
}

func TestPinnedHomeStaysHaltedOnAnUnreadableRecord(t *testing.T) {
	s := Pinned([]string{"a"}, nil)
	k := Sink{Set: s, Log: quiet()}
	s.Begin()
	s.Observe(rec("a", Halted, true, ""))
	s.Commit()
	if s.Has("a") {
		t.Fatal("a halted pinned home carried")
	}
	k.Take("presence.home.a.v1", []byte(`{"v":2}`), time.Now())
	if s.Has("a") {
		t.Fatal("an unreadable record brought a halted pinned home back")
	}
	k.Take("presence.home.a.v1", []byte(`{"v":1,"channel":"a","state":"active","by":"","why":"","at":0,`+
		`"public":false,"bindings":{"mattermost":"a"},"chat_ids":{},"iat":1}`), time.Now())
	if !s.Has("a") {
		t.Fatal("a readable active record does not carry the pinned home again")
	}
}

func TestNothingCarriedBeforeTheRecordsAndNeverAReservedName(t *testing.T) {
	s := Pinned([]string{"a", "presence"}, nil)
	if s.Has("a") || len(s.List()) != 0 {
		t.Fatal("a pinned home carried before the records were read")
	}
	s.Begin()
	s.Commit()
	if !s.Has("a") || s.Has("presence") || !reflect.DeepEqual(s.List(), []string{"a"}) {
		t.Fatalf("List %v", s.List())
	}
	d := Directory(nil)
	d.Begin()
	d.Observe(rec("presence", Active, true, mmID))
	d.Commit()
	if d.Has("presence") {
		t.Fatal("a home named presence carried")
	}
}

// ADR-016 decision 4, RT-6.42 step 15: a bridge refuses a binding to a chat channel more open than the bus channel.
func openOf(open *bool, reads *int, err *error) func(context.Context, string) (bool, error) {
	return func(context.Context, string) (bool, error) {
		*reads++
		if *err != nil {
			return false, *err
		}
		return *open, nil
	}
}

func directoryWith(open func(context.Context, string) (bool, error), public bool, iat int64) *Set {
	s := Directory(func(context.Context, string) (string, error) { return mmID, nil }).WithOpen(open)
	r := rec("a", Active, true, mmID)
	r.Public, r.IAT = public, iat
	s.Begin()
	s.Observe(r)
	s.Commit()
	return s
}

func TestAHomeThatIsNotPublicIsNotCarriedIntoAnOpenChannel(t *testing.T) {
	ctx := context.Background()
	for _, tc := range []struct {
		name         string
		public, open bool
		ok           bool
	}{
		{"private home, private channel", false, false, true},
		{"private home, open channel", false, true, false},
		{"public home, open channel", true, true, true},
		{"public home, private channel (less open)", true, false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			open, reads, none := tc.open, 0, error(nil)
			s := directoryWith(openOf(&open, &reads, &none), tc.public, 1)
			for i := 0; i < 3; i++ { // every use, not only the first
				id, err := s.ChannelID(ctx, "a")
				if tc.ok && (err != nil || id != mmID) {
					t.Fatalf("refused: %q %v", id, err)
				}
				if !tc.ok && !errors.Is(err, ErrOpenChannel) {
					t.Fatalf("carried into an open channel: %q %v", id, err)
				}
			}
			if tc.public && reads != 0 {
				t.Errorf("a public home read the channel's type %d times", reads)
			}
			if !tc.public && reads != 1 {
				t.Errorf("the type is read once within its lifetime, not %d times", reads)
			}
		})
	}
}

func TestTheReadingOfTheTypeHoldsForAShortWhileAndFollowsTheRecord(t *testing.T) {
	ctx := context.Background()
	open, reads, none := false, 0, error(nil)
	clock := time.Now()
	s := directoryWith(openOf(&open, &reads, &none), false, 1)
	s.now = func() time.Time { return clock }
	if _, err := s.ChannelID(ctx, "a"); err != nil || reads != 1 {
		t.Fatalf("a private home in a private channel: %v, reads %d", err, reads)
	}
	// an administrator opens the channel: not seen before the lifetime is over
	open = true
	clock = clock.Add(openTTL - time.Second)
	if _, err := s.ChannelID(ctx, "a"); err != nil || reads != 1 {
		t.Fatalf("within the lifetime: %v, reads %d", err, reads)
	}
	clock = clock.Add(2 * time.Second)
	if _, err := s.ChannelID(ctx, "a"); !errors.Is(err, ErrOpenChannel) || reads != 2 {
		t.Fatalf("after the lifetime the open channel is seen: %v, reads %d", err, reads)
	}
	// and it is carried again once it is private (not "open for ever")
	open = false
	clock = clock.Add(openTTL)
	if _, err := s.ChannelID(ctx, "a"); err != nil || reads != 3 {
		t.Fatalf("carried again once private: %v, reads %d", err, reads)
	}
	// Mattermost announces a privacy change: the reading is dropped at once
	open = true
	s.ChannelChanged(mmID)
	if _, err := s.ChannelID(ctx, "a"); !errors.Is(err, ErrOpenChannel) || reads != 4 {
		t.Fatalf("a privacy change is read at once: %v, reads %d", err, reads)
	}
	// a changed record reads again; the home public: nothing to refuse
	s.Begin()
	r := rec("a", Active, true, mmID)
	r.Public, r.IAT = true, 2
	s.Observe(r)
	s.Commit()
	if _, err := s.ChannelID(ctx, "a"); err != nil || reads != 4 {
		t.Fatalf("a public home in an open channel: %v, reads %d", err, reads)
	}
}

func TestAnUnreadableTypeFailsClosedAndRecovers(t *testing.T) {
	ctx := context.Background()
	open, reads, failure := false, 0, errors.New("boom")
	s := directoryWith(openOf(&open, &reads, &failure), false, 1)
	if _, err := s.ChannelID(ctx, "a"); err == nil || errors.Is(err, ErrOpenChannel) {
		t.Fatalf("carried although the channel's type could not be read, or called open: %v", err)
	}
	failure = nil
	if _, err := s.ChannelID(ctx, "a"); err != nil {
		t.Fatalf("the failure was kept: %v", err)
	}
}

func TestTheTypeIsReadByTheIdThatIsCarried(t *testing.T) {
	var asked []string
	s := Directory(func(context.Context, string) (string, error) { return mmID, nil }).WithOpen(
		func(_ context.Context, id string) (bool, error) { asked = append(asked, id); return false, nil })
	r := rec("a", Active, true, mmID)
	s.Begin()
	s.Observe(r)
	s.Commit()
	if _, err := s.ChannelID(context.Background(), "a"); err != nil || len(asked) != 1 || asked[0] != mmID {
		t.Fatalf("asked %v (%v)", asked, err)
	}
}

func TestAPinnedHomeWithoutARecordHasNoPrivacyToCompare(t *testing.T) {
	s := Pinned([]string{"a"}, func(context.Context, string) (string, error) { return mmID, nil }).WithOpen(
		func(context.Context, string) (bool, error) { return true, nil })
	s.Begin()
	s.Commit()
	if id, err := s.ChannelID(context.Background(), "a"); err != nil || id != mmID {
		t.Fatalf("a pinned home without a record is refused: %q %v", id, err)
	}
}

func TestAllowedIsTheGuardForThePathsThatResolveTheChannelThemselves(t *testing.T) {
	open, reads, none := true, 0, error(nil)
	s := directoryWith(openOf(&open, &reads, &none), false, 1)
	if err := s.Allowed(context.Background(), "a", mmID); !errors.Is(err, ErrOpenChannel) {
		t.Fatalf("history or a file into an open channel of a home that is not public: %v", err)
	}
	if err := (*Set)(nil).Allowed(context.Background(), "a", mmID); err != nil {
		t.Fatalf("a nil set: %v", err)
	}
}

func TestTheAgentsOfAHomeInAnOpenChannelAreNoneEither(t *testing.T) {
	open, reads, none := true, 0, error(nil)
	s := Directory(func(context.Context, string) (string, error) { return mmID, nil }).WithOpen(openOf(&open, &reads, &none))
	r := rec("a", Active, true, mmID)
	r.Agents = &Agents{}
	s.Begin()
	s.Observe(r)
	s.Commit()
	if name, ag, err := s.AgentsOf(context.Background(), mmID); name != "" || ag != nil || err == nil {
		t.Fatalf("settings of a home that is not bridged: %q %v %v", name, ag, err)
	}
}

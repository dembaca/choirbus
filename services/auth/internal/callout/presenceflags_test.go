package callout

import (
	"testing"
	"time"
)

// RT-6.54 step 8: the two follow flags of a presence count only from a fresh, live presence,
// and only as a literal true.
func TestPresenceFlagsCountOnlyFromAFreshPresence(t *testing.T) {
	now := time.Date(2026, 12, 15, 12, 0, 0, 0, time.UTC)
	at := func(d time.Duration) string { return now.Add(-d).Format(time.RFC3339Nano) }
	for _, c := range []struct {
		name                string
		body, time          string
		follows, pinned, ok bool
	}{
		{"both", `{"v":1,"status":"online","follows":true,"pinned":true}`, at(time.Second), true, true, true},
		{"pinned only, away", `{"v":1,"status":"away","pinned":true}`, at(89 * time.Second), false, true, true},
		{"an older host says neither", `{"v":1,"status":"online"}`, at(time.Second), false, false, true},
		{"a word is no true", `{"v":1,"status":"online","follows":"true","pinned":1}`, at(time.Second), false, false, true},
		{"not fresh", `{"v":1,"status":"online","follows":true,"pinned":true}`, at(90 * time.Second), false, false, false},
		{"a bye", `{"v":1,"status":"bye","follows":true,"pinned":true}`, at(time.Second), false, false, false},
		{"no JSON", `follows`, at(time.Second), false, false, false},
		{"no time", `{"v":1,"status":"online","pinned":true}`, "", false, false, false},
	} {
		follows, pinned, ok := presenceFlags(directMsg{Data: []byte(c.body), Time: c.time}, now)
		if follows != c.follows || pinned != c.pinned || ok != c.ok {
			t.Errorf("%s: got %v %v %v", c.name, follows, pinned, ok)
		}
	}
	// a name that is no single subject token is never read: no wildcard reaches the stream
	for _, bad := range [][2]string{{"a", "x.y"}, {"a", "*"}, {"a", ">"}, {"", "x"}, {"a", "x y"}, {"-", "x"}, {"A B", "x"}, {"a*", "x"}} {
		if _, _, ok, err := (PresenceFlags{Presence: "presence"}).TrustFlags(t.Context(), bad[0], bad[1]); ok || err != nil {
			t.Errorf("%q %q: read", bad[0], bad[1])
		}
	}
}

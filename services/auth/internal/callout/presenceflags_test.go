package callout

import (
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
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
		said, ok := presenceFlags(directMsg{Data: []byte(c.body), Time: c.time}, now)
		if said.Follows != c.follows || said.Pinned != c.pinned || said.Approvals != nil || ok != c.ok {
			t.Errorf("%s: got %+v %v", c.name, said, ok)
		}
	}
	// a name that is no single subject token is never read: no wildcard reaches the stream
	for _, bad := range [][2]string{{"a", "x.y"}, {"a", "*"}, {"a", ">"}, {"", "x"}, {"a", "x y"}, {"-", "x"}, {"A B", "x"}, {"a*", "x"}} {
		if _, ok, err := (PresenceFlags{Presence: "presence"}).TrustFlags(t.Context(), bad[0], bad[1]); ok || err != nil {
			t.Errorf("%q %q: read", bad[0], bad[1])
		}
	}
}

// RT-6.52 step 13: the level of signed approvals counts only whole and of its form, from the same
// fresh presence; a malformed one costs only itself, never the flags beside it.
func TestPresenceApprovalsCountOnlyWhole(t *testing.T) {
	now := time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)
	read := func(approvals, status string, age time.Duration) (directory.AgentPresence, bool) {
		return presenceFlags(directMsg{Data: []byte(`{"v":1,"status":"` + status + `","pinned":true,"approvals":` + approvals + `}`),
			Time: now.Add(-age).Format(time.RFC3339Nano)}, now)
	}
	for body, want := range map[string]directory.AgentApprovals{
		`{"level":"host","until":1790000000,"iat":1789000000}`: {Level: "host", Until: 1790000000, Iat: 1789000000},
		`{"level":"all"}`:                   {Level: "all"},
		`{"level":"all","iat":7}`:           {Level: "all", Iat: 7}, // withdrawn, ended or in doubt
		`{"level":"all","until":9,"iat":7}`: {Level: "all", Until: 9, Iat: 7},
		`{"level":"none","until":9007199254740991,"iat":9007199254740991}`:        {Level: "none", Until: maxSafeInt, Iat: maxSafeInt},
		`{"level":"most","until":9,"iat":7,"asks":["n1:home:1"],"later":{"a":1}}`: {Level: "most", Until: 9, Iat: 7}, // a later host
	} {
		if said, ok := read(body, "online", time.Second); !ok || said.Approvals == nil || *said.Approvals != want {
			t.Errorf("%s: got %+v %v", body, said.Approvals, ok)
		}
	}
	for _, bad := range []string{
		`null`, `true`, `"host"`, `[]`, `{}`, `7`,
		`{"level":"later","until":9,"iat":7}`, `{"level":"All"}`, `{"Level":"all"}`, `{"level":""}`, `{"level":null}`, `{"level":true}`, `{"level":["all"]}`,
		`{"level":"host"}`, `{"level":"host","iat":7}`, `{"level":"host","until":9}`, `{"level":"all","until":9}`, // no record in force
		`{"level":"all","iat":true}`, `{"level":"all","iat":"7"}`, `{"level":"all","iat":null}`, `{"level":"all","iat":0}`,
		`{"level":"all","iat":-7}`, `{"level":"all","iat":7.0}`, `{"level":"all","iat":7e3}`, `{"level":"all","iat":9007199254740992}`,
		`{"level":"all","iat":99999999999999999999999999}`, `{"level":"all","iat":[7]}`,
		`{"level":"host","until":true,"iat":7}`, `{"level":"host","until":"9","iat":7}`, `{"level":"host","until":1e400,"iat":7}`,
		`{"level":"all","asks":"` + strings.Repeat("a", approvalsMax) + `"}`,
	} {
		if said, ok := read(bad, "online", time.Second); !ok || !said.Pinned || said.Approvals != nil {
			t.Errorf("%.80s: got %+v %v", bad, said, ok)
		}
	}
	good := `{"level":"host","until":9,"iat":7}`
	if said, ok := read(good, "online", 90*time.Second); ok || said.Approvals != nil {
		t.Errorf("silent for 90 s: got %+v", said)
	}
	if said, ok := read(good, "bye", time.Second); ok || said.Approvals != nil {
		t.Errorf("a bye: got %+v", said)
	}
}

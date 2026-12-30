package callout

import (
	"encoding/json"
	"reflect"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// RT-6.62 step 10: a presence of an `ad-hoc` home states `pattern`; the login service
// reads its own keys beside it.
func TestPresenceFlagsPassOverThePattern(t *testing.T) {
	now := time.Date(2026, 12, 15, 12, 0, 0, 0, time.UTC)
	said, ok := presenceFlags(directMsg{Time: now.Format(time.RFC3339Nano),
		Data: []byte(`{"v":1,"status":"online","follows":true,"pinned":true,"pattern":"ad-hoc"}`)}, now)
	if !ok || !said.Follows || !said.Pinned {
		t.Fatalf("%+v %v: a presence with the pattern must count", said, ok)
	}
}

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
		if want := (directory.AgentPresence{Follows: c.follows, Pinned: c.pinned}); said != want || ok != c.ok {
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

var atNoon = time.Date(2026, 12, 23, 12, 0, 0, 0, time.UTC)

// readApprovals is what a presence of that age with that `approvals` states.
func readApprovals(approvals, status string, age time.Duration) (directory.AgentPresence, bool) {
	return presenceFlags(directMsg{Data: []byte(`{"v":1,"status":"` + status + `","pinned":true,"approvals":` + approvals + `}`),
		Time: atNoon.Add(-age).Format(time.RFC3339Nano)}, atNoon)
}

// RT-6.52 step 13: the level of signed approvals, with the end and the number of its record.
func TestPresenceApprovalsAreReadWhole(t *testing.T) {
	for body, want := range map[string]directory.AgentApprovals{
		`{"level":"host","until":1790000000,"iat":1789000000}`: {Level: "host", Until: 1790000000, Iat: 1789000000},
		`{"level":"all"}`:                   {Level: "all"},
		`{"level":"all","iat":7}`:           {Level: "all", Iat: 7}, // withdrawn, ended or in doubt
		`{"level":"all","until":9,"iat":7}`: {Level: "all", Until: 9, Iat: 7},
		`{"level":"none","until":9007199254740991,"iat":9007199254740991}`:        {Level: "none", Until: maxSafeInt, Iat: maxSafeInt},
		`{"level":"most","until":9,"iat":7,"asks":["n1:home:1"],"later":{"a":1}}`: {Level: "most", Until: 9, Iat: 7, Asks: []string{"n1:home:1"}}, // and a later host's key
	} {
		said, _ := readApprovals(body, "online", time.Second)
		if !reflect.DeepEqual(said.Approvals, &want) {
			t.Errorf("%s: got %+v", body, said.Approvals)
		}
	}
}

// RT-6.52 step 13: the open asks for which an unsigned approval is enough: at most 16 ids of a post on
// the bus, none twice; a malformed list costs only itself, never the level and the number beside it.
func TestPresenceAsksCostOnlyThemselves(t *testing.T) {
	list := func(n int) (ids []string, raw string) {
		for i := range n { // the longest ids there are
			ids = append(ids, "n1:"+strings.Repeat("a", 64)+":"+strconv.Itoa(100000000000000000+i))
		}
		b, _ := json.Marshal(ids)
		return ids, string(b)
	}
	most, full := list(approvalAsksMax)
	_, over := list(approvalAsksMax + 1)
	for asks, want := range map[string][]string{
		`["n1:home:1","n1:my-home_2:20"]`: {"n1:home:1", "n1:my-home_2:20"}, full: most, `[]`: {}, `null`: nil,
		over: nil, `["n1:home:1","n1:home:1"]`: nil, `"n1:home:1"`: nil, `{"a":"n1:home:1"}`: nil, `7`: nil, `["n1:home:1",7]`: nil,
		`["n1:home:1",null]`: nil, `[["n1:home:1"]]`: nil, `[""]`: nil, `["n1:home:0"]`: nil, `["n1:home:01"]`: nil, `["n1:@dm:1"]`: nil,
		`["n1:Home:1"]`: nil, `["n1:-home:1"]`: nil, `["n1:home:1\n"]`: nil, `[" n1:home:1"]`: nil, `["N1:home:1"]`: nil,
		`["n1:home:1234567890123456789"]`: nil, `["n1:` + strings.Repeat("a", 65) + `:1"]`: nil, `["abcdefghijklmnopqrstuvwxyz"]`: nil,
	} {
		said, ok := readApprovals(`{"level":"host","until":9007199254740991,"iat":9007199254740991,"asks":`+asks+`}`, "online", time.Second)
		if whole := (directory.AgentApprovals{Level: "host", Until: maxSafeInt, Iat: maxSafeInt, Asks: want}); !ok || !reflect.DeepEqual(said.Approvals, &whole) {
			t.Errorf("%.90s: got %+v", asks, said.Approvals)
		}
	}
}

// RT-6.52 step 13: a malformed statement costs only itself, never the flags beside it.
func TestPresenceApprovalsOfAnotherFormAreLeftOut(t *testing.T) {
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
		said, ok := readApprovals(bad, "online", time.Second)
		if want := (directory.AgentPresence{Pinned: true}); said != want || !ok {
			t.Errorf("%.80s: got %+v %v", bad, said, ok)
		}
	}
}

func TestPresenceApprovalsNeedAFreshPresence(t *testing.T) {
	for status, age := range map[string]time.Duration{"online": 90 * time.Second, "bye": time.Second} {
		said, ok := readApprovals(`{"level":"host","until":9,"iat":7}`, status, age)
		if said != (directory.AgentPresence{}) || ok {
			t.Errorf("%s, %s old: got %+v", status, age, said)
		}
	}
}

// readForeign is what a presence of that age with that `foreign_requests` states.
func readForeign(said, status string, age time.Duration) (directory.AgentPresence, bool) {
	return presenceFlags(directMsg{Data: []byte(`{"v":1,"status":"` + status + `","pinned":true,"foreign_requests":` + said + `}`),
		Time: atNoon.Add(-age).Format(time.RFC3339Nano)}, atNoon)
}

// RT-6.52 step 13, #1495: the number of the foreign-requests record the host holds in force.
func TestPresenceForeignRequestsNumberIsRead(t *testing.T) {
	for body, want := range map[string]int64{
		`{"iat":1}`: 1, `{"iat":1790000000}`: 1790000000, `{"iat":9007199254740991}`: maxSafeInt,
		`{"iat":7,"later":{"a":1}}`: 7, // a later host's key
	} {
		said, ok := readForeign(body, "online", time.Second)
		whole := directory.AgentPresence{Pinned: true, ForeignRequests: &directory.AgentForeignRequests{Iat: want}}
		if !ok || !reflect.DeepEqual(said, whole) {
			t.Errorf("%s: got %+v", body, said.ForeignRequests)
		}
	}
}

// RT-6.52 step 13, #1495: a malformed statement costs only itself; a stale or gone presence states none.
func TestPresenceForeignRequestsOfAnotherFormAreLeftOut(t *testing.T) {
	for _, bad := range []string{
		`null`, `true`, `7`, `"7"`, `[]`, `[7]`, `{}`, `{"Iat":7}`, `{"iat":null}`, `{"iat":true}`, `{"iat":"7"}`, `{"iat":[7]}`,
		`{"iat":0}`, `{"iat":-7}`, `{"iat":7.0}`, `{"iat":7e3}`, `{"iat":9007199254740992}`, `{"iat":99999999999999999999999999}`,
		`{"iat":7,"later":"` + strings.Repeat("a", approvalsMax) + `"}`,
	} {
		said, ok := readForeign(bad, "online", time.Second)
		if want := (directory.AgentPresence{Pinned: true}); said != want || !ok {
			t.Errorf("%.80s: got %+v %v", bad, said, ok)
		}
	}
	for status, age := range map[string]time.Duration{"online": 90 * time.Second, "bye": time.Second} {
		if said, ok := readForeign(`{"iat":7}`, status, age); said != (directory.AgentPresence{}) || ok {
			t.Errorf("%s, %s old: got %+v", status, age, said)
		}
	}
}

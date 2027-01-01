package consumers

import (
	"slices"
	"strings"
	"testing"
)

// collide says whether two filters can match one subject, as NATS checks a consumer's
// FilterSubjects (it refuses a consumer whose filters overlap).
func collide(a, b string) bool {
	x, y := strings.Split(a, "."), strings.Split(b, ".")
	for i := 0; i < len(x) && i < len(y); i++ {
		if x[i] == ">" || y[i] == ">" {
			return true
		}
		if x[i] != y[i] && x[i] != "*" && y[i] != "*" {
			return false
		}
	}
	return len(x) == len(y)
}

// ADR-035 point 3: a member's presence filters are exact for every agent, one per home record kind,
// never a wildcard that reads a whole stream; an owner or agent that is no subject token is left
// out; no two filters overlap, whatever the owner tokens are named. A home's role wishes are its
// one tail wildcard, <presence>.wish.<home>.>, and its role record <presence>.role.<home>.*
// (RT-6.70 step 3): owners named "wish" and "role" keep their exact presence beside them. #1623:
// of the agents the member owns alone (the sphere's Anchor) also the machine record, never of the
// sphere's other agents, whatever their owners are named.
func TestAMembersPresenceFiltersAreExactAndNeverOverlap(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence"}}
	login := "u" + strings.Repeat("a", 55)
	sp := MemberSphere{
		Anchor: "ann.k",
		Homes:  []string{"home", "home", "Bad.Home", "crown"},
		Agents: []MemberAgent{
			{Name: "a1", Owner: "ann.k"}, {Name: "a1", Owner: "ann.k"},
			{Name: "a2", Owner: "crown"}, {Name: "a3", Owner: "attest"}, {Name: "a4", Owner: "person"},
			{Name: "a5", Owner: "member"}, {Name: "a6", Owner: "ask"}, {Name: "a8", Owner: "wish"}, {Name: "a9", Owner: "role"},
			{Name: "a7", Owner: "Not An Anchor"}, {Name: "a.b", Owner: "x"}, {Name: "*", Owner: "x"}, {Name: "person", Owner: "x"},
		},
	}
	f := m.memberFilters(login, sp)
	want := []string{"presence.person." + login + ".v1",
		"presence.ann~k.a1", "presence.machine.ann~k.a1", "presence.attest.a1.v1",
		"presence.crown.a2", "presence.attest.a2.v1",
		"presence.attest.a3", "presence.attest.a3.v1",
		"presence.person.a4", "presence.attest.a4.v1",
		"presence.member.a5", "presence.attest.a5.v1",
		"presence.ask.a6", "presence.attest.a6.v1",
		"presence.wish.a8", "presence.attest.a8.v1",
		"presence.role.a9", "presence.attest.a9.v1",
		"presence.crown.home.*", "presence.member.home.*", "presence.ask.home.*", "presence.askhint.home.*", "presence.askrefused.home.*",
		"presence.wish.home.>", "presence.role.home.*",
		"presence.crown.crown.*", "presence.member.crown.*", "presence.ask.crown.*", "presence.askhint.crown.*", "presence.askrefused.crown.*",
		"presence.wish.crown.>", "presence.role.crown.*"}
	if !slices.Equal(f, want) {
		t.Fatalf("filters\n%v\nwant\n%v", f, want)
	}
	for i, a := range f {
		wish := strings.HasPrefix(a, "presence.wish.") && strings.HasSuffix(a, ".>") && strings.Count(a, ".") == 3
		if strings.Contains(a, ">") && !wish || strings.Count(a, "*") > 1 || strings.HasSuffix(a, ".*") && strings.Count(a, ".") < 3 {
			t.Errorf("a wide filter %s", a)
		}
		for _, b := range f[i+1:] {
			if collide(a, b) {
				t.Errorf("%s and %s overlap", a, b)
			}
		}
	}
	// with nothing in the sphere: the login's own record alone
	if got := m.memberFilters(login, MemberSphere{}); !slices.Equal(got, []string{"presence.person." + login + ".v1"}) {
		t.Fatalf("empty sphere %v", got)
	}
}

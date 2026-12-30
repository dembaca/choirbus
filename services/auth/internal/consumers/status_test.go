package consumers

import (
	"slices"
	"strings"
	"testing"
)

// RT-6.66: the central services' status records are delivered by an operator's presence
// consumer and by no other: no agent's consumer, whatever the agent, its owner or its channels
// are named, no member's reader, and neither the bridge's presences nor the console's metrics
// consumer, whose presence filters have three tokens. A record has four tokens: an owner named
// "service" gives its agents presence.service.<agent>, three tokens, which is none.
func TestOnlyAnOperatorsConsumerDeliversTheStatusRecords(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence", Stats: "stats"}}
	records := []string{ServiceStatusSubject("presence", "auth"), ServiceStatusSubject("presence", "bridge")}
	if !slices.Equal(records, []string{"presence.service.auth.v1", "presence.service.bridge.v1"}) ||
		ServiceStatusFilter("presence") != "presence.service.*.v1" {
		t.Fatalf("the subjects changed: %v, %s", records, ServiceStatusFilter("presence"))
	}
	names := []string{"service", "auth", "bridge", "v1", "agent-a"}
	for _, agent := range names {
		for _, owner := range names {
			for _, w := range m.desired(agent, owner, "service", []string{"service", "auth", "bridge", "v1"}, true, true) {
				for _, f := range w.filters {
					if collide(f, "presence.service.*.*") {
						t.Errorf("agent %s of %s: consumer %s delivers the status records by %s", agent, owner, w.name, f)
					}
				}
			}
		}
	}
	login := "u" + strings.Repeat("a", 55)
	var agents []MemberAgent
	for _, a := range names {
		for _, o := range names {
			agents = append(agents, MemberAgent{Name: a, Owner: o})
		}
	}
	for _, f := range m.memberFilters(login, MemberSphere{Homes: names, Agents: agents}) {
		if collide(f, "presence.service.*.*") {
			t.Errorf("a member's reader delivers the status records by %s", f)
		}
	}
	// the bridge's presences consumer and the console's metrics consumer (metrics.go)
	for _, f := range []string{"presence.*.*", "presence.ask.*.*"} {
		if collide(f, "presence.service.*.*") {
			t.Errorf("%s matches the status records", f)
		}
	}
	for _, r := range records {
		n := 0
		for _, f := range m.personFilters(login, []string{"home"}) {
			if match(f, r) {
				n++
			}
		}
		if n != 1 {
			t.Errorf("%d of an operator's filters deliver %s", n, r)
		}
	}
}

// delivering counts the filters that deliver a subject.
func delivering(filters []string, subject string) int {
	n := 0
	for _, f := range filters {
		if match(f, subject) {
			n++
		}
	}
	return n
}

// noAgentConsumerReadsMachines checks every consumer an agent may be given, under each of
// these names as the agent's and as the owner's.
func noAgentConsumerReadsMachines(t *testing.T, m *Manager, names []string) {
	t.Helper()
	for _, agent := range names {
		for _, owner := range names {
			for _, w := range m.desired(agent, owner, "machine", []string{"machine", "ann~k"}, true, true) {
				for _, f := range w.filters {
					if collide(f, MachineFilter("presence")) {
						t.Errorf("agent %s of %s: consumer %s delivers the machine records by %s", agent, owner, w.name, f)
					}
				}
			}
		}
	}
}

// #1623: a machine record is read by an operator's consumer alone among the wide ones, and by a
// member's reader only for the agents the member owns: an agent's own presence consumer (three
// tokens), the bridge's, the metrics', and a member's filters without the owned rule deliver
// none, whatever the owner tokens are named.
func TestAMachineRecordIsAnOperatorsAndAnOwnersAlone(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence", Stats: "stats"}}
	if got := MachineSubject("presence", "ann~k", "agent-a"); got != "presence.machine.ann~k.agent-a" ||
		MachineFilter("presence") != "presence.machine.*.*" {
		t.Fatalf("the subjects changed: %s, %s", got, MachineFilter("presence"))
	}
	records := []string{MachineSubject("presence", "ann~k", "agent-a"), MachineSubject("presence", "crown", "agent-b")}
	for _, r := range records {
		if n := delivering(m.personFilters("u"+strings.Repeat("a", 55), []string{"home"}), r); n != 1 {
			t.Errorf("%d of an operator's filters deliver %s", n, r)
		}
	}
	names := []string{"machine", "ann~k", "v1", "agent-a"}
	noAgentConsumerReadsMachines(t, m, names)
	// a member's reader without the owned rule (no anchor) delivers none
	for _, f := range m.memberFilters("u"+strings.Repeat("a", 55), MemberSphere{Homes: names,
		Agents: []MemberAgent{{Name: "agent-a", Owner: "ann.k"}, {Name: "agent-b", Owner: "crown"}}}) {
		if collide(f, MachineFilter("presence")) {
			t.Errorf("a member's reader without an anchor delivers the machine records by %s", f)
		}
	}
	// with the anchor: the owned agent's exact machine subject alone, the sphere's others none
	f := m.memberFilters("u"+strings.Repeat("a", 55), MemberSphere{Anchor: "ann.k",
		Agents: []MemberAgent{{Name: "agent-a", Owner: "ann.k"}, {Name: "agent-b", Owner: "crown"}, {Name: "agent-c", Owner: "-"}}})
	want := []string{"presence.person.u" + strings.Repeat("a", 55) + ".v1",
		"presence.ann~k.agent-a", "presence.machine.ann~k.agent-a", "presence.attest.agent-a.v1",
		"presence.crown.agent-b", "presence.attest.agent-b.v1"}
	if !slices.Equal(f, want) {
		t.Fatalf("member filters\n%v\nwant\n%v", f, want)
	}
	owned := map[string]int{records[0]: 1}
	for _, r := range records {
		if n := delivering(f, r); n != owned[r] {
			t.Errorf("%d of the member's filters deliver %s", n, r)
		}
	}
	// the bridge's presences consumer and the console's metrics consumer (metrics.go)
	for _, x := range []string{"presence.*.*", "presence.ask.*.*"} {
		if collide(x, MachineFilter("presence")) {
			t.Errorf("%s matches the machine records", x)
		}
	}
}

// RT-6.66: an operator's presence filters never overlap, whatever the channels are named (NATS
// refuses a consumer whose filters do): the four-token ones differ in their second token.
func TestAnOperatorsPresenceFiltersNeverOverlap(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence", Stats: "stats"}}
	f := m.personFilters("u"+strings.Repeat("a", 55), []string{"home", "service", "auth", "bridge", "v1", "person", "attest", "crown"})
	if !slices.Contains(f, "presence.service.*.v1") {
		t.Fatalf("no status filter: %v", f)
	}
	for i, a := range f {
		for _, b := range f[i+1:] {
			if collide(a, b) {
				t.Errorf("%s and %s overlap", a, b)
			}
		}
	}
}

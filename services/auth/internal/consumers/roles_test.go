package consumers

import (
	"slices"
	"strings"
	"testing"
)

// RT-6.70 step 3: the steering roles are read by the home's agents, on their presence consumer and
// for the hello's home alone, and by the console, for each home an operator sees and each home of a
// member's sphere: the filters <presence>.wish.<home>.> and <presence>.role.<home>.*, two more per
// home, no new consumer and no new deliver subject. None of them overlaps another filter of the
// same consumer (NATS refuses such a consumer).

// presenceFilters are the filters of agent-a's presence consumer for home and channels.
func presenceFilters(m *Manager, home string, channels []string) []string {
	for _, w := range m.desired("agent-a", "alice", home, channels, true, true) {
		if w.presence {
			return w.filters
		}
	}
	return nil
}

// noOverlap fails for two filters of f that can match one subject.
func noOverlap(t *testing.T, what string, f []string) {
	t.Helper()
	for i, a := range f {
		for _, b := range f[i+1:] {
			if collide(a, b) {
				t.Errorf("%s: %s and %s overlap", what, a, b)
			}
		}
	}
}

func TestAnAgentReadsTheRoleWishesAndTheRoleRecordOfItsHomeAlone(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence", Stats: "stats"}}
	f := presenceFilters(m, "home", []string{"home", "ga"})
	for _, want := range []string{"presence.wish.home.>", "presence.role.home.*"} {
		if !slices.Contains(f, want) {
			t.Errorf("no filter %s: %v", want, f)
		}
	}
	gets := func(s string) bool {
		return slices.ContainsFunc(f, func(filter string) bool { return match(filter, s) })
	}
	for s, want := range map[string]bool{
		"presence.wish.home.agent-b.crown.ann~k":    true,
		"presence.wish.home.agent-a.reviewer.ann~k": true,
		"presence.role.home.agent-b":                true,
		"presence.wish.ga.agent-b.crown.ann~k":      false, // a guest channel's
		"presence.role.ga.agent-b":                  false,
		"presence.wish.other.agent-b.crown.ann~k":   false,
		"presence.role.other.agent-b":               false,
	} {
		if got := gets(s); got != want {
			t.Errorf("%s: delivered %v, want %v", s, got, want)
		}
	}
	noOverlap(t, "the agent's presence", f)
	// no home, or a home that is not granted: no role filter at all
	for name, f := range map[string][]string{
		"no home":          presenceFilters(m, "", []string{"ga"}),
		"home not granted": presenceFilters(m, "home", []string{"ga"}),
	} {
		for _, filter := range f {
			if strings.HasPrefix(filter, "presence.wish.") || strings.HasPrefix(filter, "presence.role.") {
				t.Errorf("%s: filter %s", name, filter)
			}
		}
	}
	// the presence consumer alone carries them
	for _, w := range m.desired("agent-a", "alice", "home", []string{"home", "ga"}, true, true) {
		if w.presence {
			continue
		}
		for _, filter := range w.filters {
			if strings.Contains(filter, ".wish.") || strings.Contains(filter, ".role.") {
				t.Errorf("consumer %s carries %s", w.name, filter)
			}
		}
	}
}

func TestTheConsoleReadsTheRoleWishesAndTheRoleRecordOfItsHomes(t *testing.T) {
	m := &Manager{cfg: Config{Bus: "bus", Presence: "presence", Stats: "stats"}}
	login := "u" + strings.Repeat("a", 55)
	homes := []string{"home", "wish", "role"}
	person := m.personFilters(login, homes)
	member := m.memberFilters(login, MemberSphere{Homes: homes, Agents: []MemberAgent{{Name: "a1", Owner: "wish"}, {Name: "a2", Owner: "role"}}})
	for what, f := range map[string][]string{"an operator's": person, "a member's": member} {
		for _, h := range homes {
			for _, want := range []string{"presence.wish." + h + ".>", "presence.role." + h + ".*"} {
				if !slices.Contains(f, want) {
					t.Errorf("%s presence: no filter %s", what, want)
				}
			}
		}
		for _, filter := range f {
			if (strings.HasPrefix(filter, "presence.wish.") || strings.HasPrefix(filter, "presence.role.")) &&
				strings.Count(filter, ".") == 3 && !slices.Contains(homes, strings.Split(filter, ".")[2]) {
				t.Errorf("%s presence: a filter of a home it does not read: %s", what, filter)
			}
		}
		noOverlap(t, what+" presence", f)
	}
	// a home the login does not read: neither
	for _, filter := range m.personFilters(login, []string{"home"}) {
		if match(filter, "presence.wish.other.agent-b.crown.ann~k") || match(filter, "presence.role.other.agent-b") {
			t.Errorf("an operator's filter %s reads another home's", filter)
		}
	}
}

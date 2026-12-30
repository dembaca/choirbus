package consumers

import "context"

// RemarkToken is the second token of a person's remark in an ask's thread,
// <bus>.note.<home>.<anchor> (#770, ADR-031 point 2). The word on the wire is not
// the name used everywhere else, so that remarks only go to hosts that can read them.
const RemarkToken = "note"

type remarksKey struct{}

// ReadsRemarks returns ctx for ReconcileGoals: when reads (the hello's `remarks`, the host
// says it reads them), the agent's people consumers get the filter for people's remarks.
// Without it they carry none, and one that is there loses it in place, its position kept.
func ReadsRemarks(ctx context.Context, reads bool) context.Context {
	if !reads {
		return ctx
	}
	return context.WithValue(ctx, remarksKey{}, true)
}

func remarksOf(ctx context.Context) bool {
	reads, _ := ctx.Value(remarksKey{}).(bool)
	return reads
}

// peopleFilters are a channel's people consumer's: the bridge's events, the console's
// answers and, for a host that reads them (ReadsRemarks), people's remarks.
func (m *Manager) peopleFilters(ch string, remarks bool) []string {
	out := []string{m.cfg.Bus + ".hu." + ch + ".*", m.cfg.Bus + ".ans." + ch + ".*"}
	if remarks {
		out = append(out, m.remarkFilter(ch))
	}
	return out
}

func (m *Manager) remarkFilter(ch string) string {
	return m.cfg.Bus + "." + RemarkToken + "." + ch + ".*"
}

package consumers

import (
	"context"
	"log/slog"
	"time"
)

// The permission prompts (console permission prompts, ADR-015 amendment,
// RT-6.43): the bridge, never an agent, publishes per agent ONE record on
// <prompt>.<owner>.<agent> (the owner's anchor as a subject token) with the
// person's pending Claude Code tool permission prompts. Only that person may
// read it: the console login's own prompts consumer (EnsurePersonPrompts)
// filters on its own anchor's token alone. The stream is kept in memory and
// starts like the ask cards: a NATS server whose login-service JetStream user
// lacks the PROMPTS stream's rights answers nothing, or one without room for it
// in its memory store answers 10028 (#1017): either way the logins go on
// without prompts, and the stream is tried again in the background.

// PromptsStarter makes the PROMPTS stream for a Manager (Start).
type PromptsStarter struct {
	M *Manager
	// Log takes the lines of the start; the Manager's log unless set.
	Log *slog.Logger
	// Try, Wait and LogEvery are notices.TryWithin, notices.RetryMax and
	// notices.OffLogEvery unless set.
	Try, Wait, LogEvery time.Duration
}

// EnsurePrompts creates the PROMPTS stream when it is missing; an existing one
// is read back and refused with ErrUnsafeStream when a safety setting differs
// (file storage included).
func (m *Manager) EnsurePrompts(ctx context.Context) error {
	return m.ensure(ctx, PromptsStream, PromptsStreamJSON(m.cfg.Prompts, m.cfg.PromptsMaxBytes), m.cfg.Prompts+".>")
}

// PromptsOn says whether the PROMPTS stream is there: until then no console
// login gets a prompts consumer. On unless a PromptsStarter keeps it off.
func (m *Manager) PromptsOn() bool { return !m.noPrompts.Load() }

// Start makes the PROMPTS stream and returns a channel closed once it tries no
// more, as AskCardsStarter.Start does.
func (s PromptsStarter) Start(ctx context.Context) (<-chan struct{}, error) {
	return streamStarter{
		what: "the permission prompts", stream: PromptsStream, off: &s.M.noPrompts, ensure: s.M.EnsurePrompts,
		bytes: orDefault(s.M.cfg.PromptsMaxBytes, DefaultPromptsMaxBytes), memory: true,
		need: "the console logins' prompts consumers need $JS.API.CONSUMER.*." + PromptsStream + " and $JS.API.CONSUMER.*." + PromptsStream + ".>",
	}.start(ctx, s.M, s.Log, s.Try, s.Wait, s.LogEvery)
}

// promptsSoft runs one step on a person's prompts consumer as askCardsSoft does.
func (m *Manager) promptsSoft(ctx context.Context, person string, step func(context.Context) error) error {
	return m.soft(ctx, &m.promptsLog, "a prompts consumer not made or removed; the next login tries again", person, step)
}

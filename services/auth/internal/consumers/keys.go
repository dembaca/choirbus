package consumers

import (
	"context"
	"log/slog"
	"time"
)

// The key list records' carrier (RT-6.55) starts like the trust objects' (ADR-024): a NATS server
// whose login-service JetStream user lacks the KEYS stream's rights answers nothing, the logins go
// on without it (the record is then not written, and a host reads none), and the stream is tried
// again in the background and taken once a reload grants the rights. An existing KEYS with unsafe
// settings found at the first try refuses the start. Every agent's keys consumer reads the records
// of all people, as its presence consumer reads their anchor records.

// KeysStarter makes the KEYS stream for a Manager (Start).
type KeysStarter struct {
	M *Manager
	// Log takes the lines of the start; the Manager's log unless set.
	Log *slog.Logger
	// Try, Wait and LogEvery are notices.TryWithin, notices.RetryMax and
	// notices.OffLogEvery unless set: the cadence of the theft notices' store.
	Try, Wait, LogEvery time.Duration
}

// EnsureKeys creates the KEYS stream when it is missing; an existing one is read back and refused
// with ErrUnsafeStream when a safety setting differs.
func (m *Manager) EnsureKeys(ctx context.Context) error {
	return m.ensure(ctx, KeysStream, KeysStreamJSON(m.cfg.Presence, m.cfg.KeysMaxBytes), KeysPrefix(m.cfg.Presence)+".>")
}

// KeysOn says whether the KEYS stream is there: until then no agent gets a keys consumer and none
// is looked for. On unless a KeysStarter keeps it off.
func (m *Manager) KeysOn() bool { return !m.noKeys.Load() }

// Start makes the KEYS stream and returns a channel closed once it tries no more (the stream is
// there, or ctx ended), as TrustStarter.Start does.
func (s KeysStarter) Start(ctx context.Context) (<-chan struct{}, error) {
	return streamStarter{
		what: "the key list records", stream: KeysStream, off: &s.M.noKeys, ensure: s.M.EnsureKeys,
		bytes: orDefault(s.M.cfg.KeysMaxBytes, DefaultKeysMaxBytes),
		need:  "the stream's rights $JS.API.STREAM.CREATE.KEYS, $JS.API.STREAM.INFO.KEYS and the host consumers' rights $JS.API.CONSUMER.*." + KeysStream + " and $JS.API.CONSUMER.*." + KeysStream + ".>",
	}.start(ctx, s.M, s.Log, s.Try, s.Wait, s.LogEvery)
}

// keysSoft runs one step on an agent's keys consumer as trustSoft does on a trust consumer: only
// a consumer of the name that is someone else's fails the login, any other failure is logged,
// throttled, and the next login tries again.
func (m *Manager) keysSoft(ctx context.Context, agent string, step func(context.Context) error) error {
	return m.soft(ctx, &m.keysLog, "a keys consumer not made or removed; the next login tries again", agent, step)
}

package consumers

import (
	"context"
	"log/slog"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/notices"
)

// The trust objects' carrier (ADR-024, ADR-022 point 4) starts like the ask
// cards (#667): a NATS server whose login-service JetStream user lacks the TRUST
// stream's rights answers nothing, the logins go on without the carrier, and the
// stream is tried again in the background and taken once a reload grants the
// rights. An existing TRUST with unsafe settings found at the first try refuses
// the start; one found only by a later try keeps the carrier off and is logged as
// an error. An agent's trust consumer reads the objects of its home, a
// console login's those of its own person (persontrust.go).

// TrustStarter makes the TRUST stream for a Manager (Start).
type TrustStarter struct {
	M *Manager
	// Log takes the lines of the start; the Manager's log unless set.
	Log *slog.Logger
	// Try, Wait and LogEvery are notices.TryWithin, notices.RetryMax and
	// notices.OffLogEvery unless set: the cadence of the theft notices' store.
	Try, Wait, LogEvery time.Duration
}

// EnsureTrust creates the TRUST stream when it is missing; an existing one is
// read back and refused with ErrUnsafeStream when a safety setting differs.
func (m *Manager) EnsureTrust(ctx context.Context) error {
	return m.ensure(ctx, TrustStream, TrustStreamJSON(m.cfg.Trust, m.cfg.TrustMaxBytes), m.cfg.Trust+".>")
}

// TrustOn says whether the TRUST stream is there: until then no agent gets a
// trust consumer and none is looked for. On unless a TrustStarter keeps it off.
func (m *Manager) TrustOn() bool { return !m.noTrust.Load() }

// Start makes the TRUST stream and returns a channel closed once it tries no
// more (the stream is there, or ctx ended), as AskCardsStarter.Start does.
func (s TrustStarter) Start(ctx context.Context) (<-chan struct{}, error) {
	return streamStarter{
		what: "the trust objects", stream: TrustStream, off: &s.M.noTrust, ensure: s.M.EnsureTrust,
		bytes: orDefault(s.M.cfg.TrustMaxBytes, DefaultTrustMaxBytes),
		need:  "the hosts' and the console logins' trust consumers need $JS.API.CONSUMER.*." + TrustStream + " and $JS.API.CONSUMER.*." + TrustStream + ".>",
	}.start(ctx, s.M, s.Log, s.Try, s.Wait, s.LogEvery)
}

// trustSoft runs one step on an agent's or a person's trust consumer as goalsSoft does on a
// goals consumer: only a consumer of the name that is someone else's fails the
// login, any other failure is logged, throttled, and the next login tries again.
func (m *Manager) trustSoft(ctx context.Context, who string, step func(context.Context) error) error {
	return m.soft(ctx, &m.trustLog, "a trust consumer not made or removed; the next login tries again", who, step)
}

// trustFillWarn is how full the stream may get before a login says so: three quarters of its
// size. When it is full the oldest message of the whole stream goes (ADR-024 point 8), so a flood
// by members of many homes could push out an owner's removal that an absent host has not read.
const trustFillWarn = 0.75

// warnTrustFill is the throttled line (at most one every notices.OffLogEvery) that TRUST is more
// than three quarters full, said at an agent's login that made its trust consumer: the stream's
// bytes and size, and where to look. A stream that cannot be read says nothing; the login goes on.
func (m *Manager) warnTrustFill(ctx context.Context) {
	si, err := m.js.StreamInfo(TrustStream, nats.Context(ctx))
	if err != nil || si.Config.MaxBytes <= 0 || float64(si.State.Bytes) < trustFillWarn*float64(si.Config.MaxBytes) {
		return
	}
	m.trustFullLog.mu.Lock()
	now := m.cfg.Now()
	if !m.trustFullLog.logged.IsZero() && now.Sub(m.trustFullLog.logged) < notices.OffLogEvery {
		m.trustFullLog.mu.Unlock()
		return
	}
	m.trustFullLog.logged = now
	m.trustFullLog.mu.Unlock()
	m.log.Warn("consumers", "event", "the trust stream is over three quarters full",
		"bytes", si.State.Bytes, "max_bytes", si.Config.MaxBytes, "messages", si.State.Msgs,
		"hint", "nats stream info "+TrustStream+": a full stream drops its oldest message, also a removal an absent host has not read yet; see who publishes")
}

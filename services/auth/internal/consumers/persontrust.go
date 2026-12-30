package consumers

import (
	"context"
	"fmt"
	"time"

	"github.com/nats-io/nats.go"
)

// The person's own signed settings, read back (#1595, RT-6.52 step 10a): a console login reads
// what the person sent on <trust>.<home>.<own anchor>, so that the page shows it in every browser,
// which checks each signature itself. Another person's records never come to it.

// PersonTrustHeartbeat is the idle heartbeat of a login's trust consumer, the one consumer of a
// person's that has one: it names the last message delivered (Nats-Last-Consumer), 0 where none
// matched, so the reader knows an empty result and a complete one from a pause.
const PersonTrustHeartbeat = 5 * time.Second

// PersonTrustName is the login's trust consumer, on TRUST. Service-side only, like the others.
func PersonTrustName(person, login string) string {
	return person + "_" + login + "_trust"
}

// PersonTrustFilter is the one subject a login's trust consumer reads:
// <trust>.*.<the login's own anchor token>, every home. "" for an anchor that is no subject token
// ("-" or empty), which gets no consumer.
func PersonTrustFilter(prefix, anchor string) string {
	tok := ownerToken(anchor)
	if tok == "-" {
		return ""
	}
	return prefix + ".*." + tok
}

// EnsurePersonTrust makes or keeps the login's trust consumer on TRUST: exactly one filter,
// <trust>.*.<this login's own anchor token>, taken from the login's own record (id.Anchor), never
// from a request; from the start of the stream, with the idle heartbeat PersonTrustHeartbeat,
// delivered on deliver.person.<login>.trust. It says whether this login made or checked it with no
// error swallowed: only then may the credential read that subject (callout). An existing right one
// is kept at a renewal: its heartbeats go on with the number it had, and nothing comes twice. None
// without the TRUST stream (TrustOn); else as EnsurePersonPrompts (ensurePersonOwn).
func (m *Manager) EnsurePersonTrust(ctx context.Context, person string, id Identity, login string) (bool, error) {
	return m.ensurePersonOwn(ctx, personOwn{
		stream: TrustStream, on: m.TrustOn, soft: m.trustSoft, filter: PersonTrustFilter(m.cfg.Trust, id.Anchor),
		cfg: nats.ConsumerConfig{
			Durable: PersonTrustName(person, login), DeliverSubject: PersonDeliver(login, "trust"),
			DeliverPolicy: nats.DeliverAllPolicy, Heartbeat: PersonTrustHeartbeat,
		},
	}, person, id, login)
}

// personOwn is one of a login's consumers that reads the subjects of the person's own anchor and
// no other (EnsurePersonPrompts, EnsurePersonTrust).
type personOwn struct {
	stream string
	on     func() bool                                                      // the stream is there
	soft   func(context.Context, string, func(context.Context) error) error // promptsSoft or trustSoft
	filter string                                                           // "": an anchor that is no subject token
	cfg    nats.ConsumerConfig                                              // the name, the deliver subject, the start, the heartbeat
}

// ensurePersonOwn makes or keeps one of them. Without a filter an existing consumer of this
// person's own is deleted; a consumer of that name that is someone else's refuses the login, any
// other failure is logged (soft) and the next login tries again.
func (m *Manager) ensurePersonOwn(ctx context.Context, o personOwn, person string, id Identity, login string) (bool, error) {
	if !personRE.MatchString(person) || !personLoginRE.MatchString(login) {
		return false, fmt.Errorf("consumers: person %q or login %q is not valid", person, login)
	}
	if !o.on() {
		return false, nil
	}
	defer m.lock("person\x00" + person)()
	if o.filter == "" {
		return false, o.soft(ctx, person, func(ctx context.Context) error {
			return m.dropPersonConsumer(ctx, o.stream, o.cfg.Durable, person)
		})
	}
	cfg := o.cfg
	cfg.AckPolicy, cfg.FilterSubjects = nats.AckNonePolicy, []string{o.filter}
	cfg.InactiveThreshold, cfg.MemoryStorage = PersonInactiveThreshold, true
	cfg.Metadata = id.into(map[string]string{metaPerson: person, metaPersonLogin: login})
	verified := false
	err := o.soft(ctx, person, func(ctx context.Context) error {
		err := m.ensurePersonConsumer(ctx, o.stream, &cfg, person)
		verified = err == nil
		return err
	})
	return verified, err
}

package consumers

import (
	"context"
	_ "embed"
	"errors"
	"fmt"
	"time"

	"github.com/nats-io/nats.go"
)

// The bridge's own resources (0.120.0): its two key-value buckets and its presence consumer,
// which the operator made by hand before (operator guide, chapter 6). The bridge's credential
// has no right to create a stream (a stream's configuration cannot be limited by a subject, and
// its sources would let it read what it must not), so the login service makes them, with the
// configuration the operator used: the files are copies of services/bridge/internal/store's
// bucket.json and seen_bucket.json, which a test keeps equal.

//go:embed bridge_bucket.json
var bridgeBucketJSON string

//go:embed bridge_seen_bucket.json
var bridgeSeenBucketJSON string

// BridgePresenceConsumer is the bridge's presence consumer, on PRESENCE: the latest presence per
// subject, delivered to deliver.bridge.presence (the bridge's own subject, which only its
// credential may subscribe to), no acks.
const BridgePresenceConsumer = "bridge_presence"

// bridgeBuckets are the two streams, by name.
var bridgeBuckets = []struct{ name, cfg string }{
	{"KV_BUS_BRIDGE", bridgeBucketJSON},
	{"KV_BUS_BRIDGE_SEEN", bridgeSeenBucketJSON},
}

func (m *Manager) bridgePresenceConfig() *nats.ConsumerConfig {
	return &nats.ConsumerConfig{
		Durable: BridgePresenceConsumer, DeliverSubject: DeliverPrefix + ".bridge.presence",
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverLastPerSubjectPolicy,
		FilterSubject: m.cfg.Presence + ".*.*",
	}
}

// EnsureBridgeResources makes the bridge's two buckets and its presence consumer when they are
// missing and changes nothing that is there: the bridge checks the buckets itself at its start
// (no direct get, its limits) and the operator's consumer may differ. It never fails the start:
// a JetStream user without the rights answers nothing, and the service says in one line which
// rights are missing and that the operator makes these by hand (the bridge then names the step
// when its bucket is missing); any other failure is logged the same way. PRESENCE must be there.
func (m *Manager) EnsureBridgeResources(ctx context.Context) {
	try := func(what string, step func(context.Context) error) bool {
		c, cancel := context.WithTimeout(ctx, 5*time.Second)
		defer cancel()
		err := step(c)
		switch {
		case err == nil:
			return true
		case noAnswer(err):
			m.log.Warn("consumers", "event", "bridge resource not made", "what", what,
				"reason", "no answer from JetStream: the login service's JetStream user needs "+
					"$JS.API.STREAM.CREATE.KV_BUS_BRIDGE, $JS.API.STREAM.CREATE.KV_BUS_BRIDGE_SEEN and "+
					"$JS.API.STREAM.INFO on both (nats-server.example.conf); the operator makes them by hand "+
					"(operator guide, chapter 6)")
		default:
			m.log.Warn("consumers", "event", "bridge resource not made", "what", what, "reason", err.Error())
		}
		return false
	}
	for _, b := range bridgeBuckets {
		if !try("the bucket "+b.name, func(c context.Context) error { return m.ensureBridgeBucket(c, b.name, b.cfg) }) {
			return
		}
	}
	try("the consumer "+BridgePresenceConsumer, m.ensureBridgePresence)
}

func (m *Manager) ensureBridgeBucket(ctx context.Context, name, cfg string) error {
	err := m.api(ctx, "$JS.API.STREAM.INFO."+name, nil, nil)
	switch {
	case err == nil:
		return nil // there: the bridge checks it
	case !isAPI(err, errStreamNotFound):
		return err
	}
	if err := m.api(ctx, "$JS.API.STREAM.CREATE."+name, cfg, nil); err != nil && !isAPI(err, errStreamNameInUse) {
		return err
	}
	m.log.Info("consumers", "event", "bridge bucket made", "stream", name)
	return nil
}

func (m *Manager) ensureBridgePresence(ctx context.Context) error {
	ci, err := m.info(ctx, PresenceStream, BridgePresenceConsumer)
	if err != nil {
		return err
	}
	if ci != nil {
		return nil // the operator's, or an earlier start's: left as it is
	}
	if _, err := m.js.AddConsumer(PresenceStream, m.bridgePresenceConfig(), nats.Context(ctx)); err != nil && !errors.Is(err, nats.ErrConsumerNameAlreadyInUse) {
		return fmt.Errorf("consumer %s: %w", BridgePresenceConsumer, err)
	}
	m.log.Info("consumers", "event", "bridge consumer made", "consumer", BridgePresenceConsumer)
	return nil
}

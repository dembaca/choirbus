package consumers

import (
	"context"
	_ "embed"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/nats-io/nats.go"
)

// The bridge's own resources (0.120.0): its two key-value buckets and its presence consumer,
// which the operator made by hand before (operator guide, installing without the chart, the bridge). The bridge's credential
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
					"$JS.API.STREAM.INFO on both (nats-server.example.conf); the operator makes the two buckets "+
					"and the consumer bridge_presence by hand (operator guide, installing without the chart, the bridge); rights granted later "+
					"take effect at the next start of the login service")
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
	for range 2 {
		var info struct {
			Config map[string]any `json:"config"`
		}
		err := m.api(ctx, "$JS.API.STREAM.INFO."+name, nil, &info)
		switch {
		case err == nil:
			// There: the bridge checks it at its start and refuses an unsafe one; the service says
			// so now, since a bucket made before it was nobody's check until the bridge starts.
			if why := unsafeBridgeBucket(name, info.Config); why != "" {
				m.log.Warn("consumers", "event", "bridge bucket left as it is", "stream", name, "reason", why+
					": the bridge refuses to start with it; the operator makes it from the bridge's files")
			}
			return nil
		case !isAPI(err, errStreamNotFound):
			return err
		}
		err = m.api(ctx, "$JS.API.STREAM.CREATE."+name, cfg, nil)
		if err == nil {
			m.log.Info("consumers", "event", "bridge bucket made", "stream", name)
			return nil
		}
		if !isAPI(err, errStreamNameInUse) {
			return err
		}
		// Made meanwhile (another instance, the operator): read back what is there.
	}
	return fmt.Errorf("stream %s: neither found nor created", name)
}

// unsafeBridgeBucket names what in an existing bucket's configuration the bridge refuses (the same
// list as services/bridge/internal/store checkShape and its direct get check); "" when none.
func unsafeBridgeBucket(stream string, c map[string]any) string {
	subjects, _ := c["subjects"].([]any)
	switch {
	case c["allow_direct"] == true:
		return "it has direct get on"
	case len(asList(c["sources"])) > 0:
		return "it has sources"
	case c["mirror"] != nil || c["mirror_direct"] == true:
		return "it is a mirror"
	case c["republish"] != nil:
		return "it republishes its messages onto a subject"
	case c["subject_transform"] != nil:
		return "it transforms its subjects"
	case len(subjects) != 1 || subjects[0] != "$KV."+strings.TrimPrefix(stream, "KV_")+".>":
		return fmt.Sprintf("its subjects are %v", subjects)
	case c["deny_delete"] != true:
		return "deny_delete is off"
	}
	return ""
}

func asList(v any) []any {
	l, _ := v.([]any)
	return l
}

func (m *Manager) ensureBridgePresence(ctx context.Context) error {
	want := m.bridgePresenceConfig()
	ci, err := m.info(ctx, PresenceStream, BridgePresenceConsumer)
	if err != nil {
		return err
	}
	if ci != nil {
		have := ci.Config
		if have.DeliverSubject != want.DeliverSubject || have.AckPolicy != want.AckPolicy ||
			have.DeliverPolicy != want.DeliverPolicy || have.FilterSubject != want.FilterSubject || len(have.FilterSubjects) > 0 {
			m.log.Warn("consumers", "event", "bridge consumer left as it is", "consumer", BridgePresenceConsumer,
				"reason", "it is there with another delivery, acks, start or filter than the operator guide's")
		}
		return nil // the operator's, or an earlier start's
	}
	if _, err := m.js.AddConsumer(PresenceStream, want, nats.Context(ctx)); err != nil && !errors.Is(err, nats.ErrConsumerNameAlreadyInUse) {
		return fmt.Errorf("consumer %s: %w", BridgePresenceConsumer, err)
	}
	m.log.Info("consumers", "event", "bridge consumer made", "consumer", BridgePresenceConsumer)
	return nil
}

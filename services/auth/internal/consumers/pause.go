package consumers

import (
	"context"
	"fmt"
	"time"

	"github.com/nats-io/nats.go"
)

// DefaultPauseAfterLoss is how long a consumer made anew at a login after a lost connection
// waits before it delivers (Config.PauseAfterLoss, RT-6.35 step 3a, #1363). The consumers
// are AckNone: while the host's old connection is dead but the server still counts it alive
// (until ping_interval × ping_max, about 4 minutes by default), whatever a consumer delivers
// before the new connection has subscribed goes to the dead socket alone and counts as
// delivered. The pause covers the time from the auth callout to the host's last subscribe in
// natsbus._open: on a local server about 310 ms from the login's start (callout and consumers
// included) to the last subscribe in the callout's rig (lost_posts_test.go logs it), and 1 to
// 2 ms from natsbus's hello to its subscriptions acknowledged
// (mcp/tests/test_lost_posts.py::test_the_subscribes_follow_the_login_well_within_the_pause).
// 10 s leaves room for a slow line of a few seconds' round trip; a scheduled renewal closes its old
// connection first and is not paused (pausedIfBound), so only a reconnect after a loss waits that
// long. A host that takes longer, while its old connection still counts alive, loses the replay to
// the dead socket again, as before the pause. The time is the login service's clock, read by the NATS server's: a skew between them
// shortens or lengthens the pause by as much. Its end does not rest on the server's timer
// alone: LiftPauses lifts the pause right after it (lift.go).
const DefaultPauseAfterLoss = 10 * time.Second

type lossKey struct{}

// AfterLoss returns ctx for ReconcileGoals: when lost (the hello's `lost`, the host's previous
// connection in its process was lost, not renewed), every consumer the reconcile makes is
// created paused until now + Config.PauseAfterLoss, the people's and the direct messages' half as
// long again (pauseOf). When not lost, ctx itself: a scheduled
// renewal, the first login of a process and an older host's login pause only what pausedIfBound says.
func AfterLoss(ctx context.Context, lost bool) context.Context {
	if !lost {
		return ctx
	}
	return context.WithValue(ctx, lossKey{}, true)
}

// pausedIfBound returns ctx marked as after a loss (AfterLoss) when w, whose old consumer was ci, is
// made anew while ci still had a push subscriber (PushBound, #1401) and this login says no `lost`:
// what the new one delivers would else go to that connection alone, before the new one has subscribed
// (RT-6.35 step 3a). At a new session's login (freshSession, the hello's "@presence") that holds for
// every consumer: a host process that died without closing its connection (power cut, frozen machine,
// network gone). At any other login only for those with a since key, which the hello's cursors start
// anew: a channel's, its people's, the direct messages'. The presence consumer, whose replay carries the
// attestation, and the goals, trust objects and key lists are never paused there: a host's view of the
// crown and of who may approve does not wait for a renewal. A host closes its old connection before a
// scheduled renewal's login, so nothing is bound then and nothing waits.
func (m *Manager) pausedIfBound(ctx context.Context, w spec, ci *consumerInfo, freshSession bool) context.Context {
	if lostOf(ctx) || !stillBound(ci) {
		return ctx // already paused as after a loss, or nobody else to deliver to
	}
	if !freshSession && w.sinceKey() == "" {
		return ctx
	}
	m.log.Info("consumers", "event", "still bound, made anew paused", "consumer", ci.Name)
	return AfterLoss(ctx, true)
}

// stillBound says whether ci, a consumer that exists, still has a push subscriber.
func stillBound(ci *consumerInfo) bool {
	return ci != nil && ci.PushBound
}

func lostOf(ctx context.Context) bool {
	lost, _ := ctx.Value(lossKey{}).(bool)
	return lost
}

// pausedConfig is a consumer's configuration with its pause_until, which the client's
// legacy ConsumerConfig does not carry.
type pausedConfig struct {
	*nats.ConsumerConfig
	PauseUntil *time.Time `json:"pause_until,omitempty"`
}

// pauseOf is how long w's consumer waits when it is made paused (add). A session's own attestation
// has a lead over the people's posts, since it says whom the session trusts: the consumers that bring
// a person's words (a channel's people, the direct messages) wait half as long again as the presence
// consumer, whose replay ends with it, and as the key lists'. The lead is that half less the time
// this login takes to make the consumers (ReconcileGoals ends with the presence one), which the
// callout's timeout bounds (callout.MaxRequestTimeout, 1.8 s): at least 3.2 s of the 5 s. It is a lead,
// no guarantee: no host may rely on it. The clocks do not change it, both pauses end by the same two.
// A channel's agents are not among them: a session's own post waits 10 s for its copy on that consumer.
func (m *Manager) pauseOf(w spec) time.Duration {
	if w.hu || w.dm {
		return m.cfg.PauseAfterLoss * 3 / 2
	}
	return m.cfg.PauseAfterLoss
}

// add creates w's consumer cfg: paused until now + pauseOf(w) when ctx is a login after a
// lost connection (AfterLoss), else as it is. The presence consumer too (#1401): made anew after a
// loss (startsOver), its replay of every presence subject, the crown claims and memberships
// included, would else go to the dead socket alone, as the posts did (#1363). While it is paused
// the host's crown view is unknown (natsbus: not synced until the replay has nothing pending), so
// the host decides nothing about the crown for those seconds (RT-6.38 step 2). The pause is set at
// the creation, never by a pause request after it: between the two the consumer would already deliver.
// A consumer read back keeps comparing as the one wanted (same): the client's config has no
// pause_until, so neither the pause nor its lifting makes a later login make it anew. It is the
// only place that makes a consumer paused, and LiftPauses lifts each pause at its end.
func (m *Manager) add(ctx context.Context, w spec, cfg *nats.ConsumerConfig) error {
	stream := w.stream
	if !lostOf(ctx) {
		_, err := m.js.AddConsumer(stream, cfg, nats.Context(ctx))
		return err
	}
	until := m.cfg.Now().Add(m.pauseOf(w)).UTC()
	// Remembered before the request: one whose answer is lost may have made the consumer.
	m.notePause(named{stream, w.name}, cfg.Metadata[metaAgent], until)
	req := struct {
		Stream string       `json:"stream_name"`
		Config pausedConfig `json:"config"`
		Action string       `json:"action"`
	}{stream, pausedConfig{cfg, &until}, "create"}
	if err := m.api(ctx, "$JS.API.CONSUMER.CREATE."+stream+"."+cfg.Durable, req, nil); err != nil {
		return fmt.Errorf("paused: %w", err)
	}
	return nil
}

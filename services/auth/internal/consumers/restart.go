package consumers

import (
	"context"
	"fmt"
	"strings"

	"github.com/nats-io/nats.go"
)

// Where an agent's consumers start at a login: the hello's since read against the credential
// (startsOf), the restart a key or the marker asks for (restartOf, #1446) and the start a new or
// restarted consumer gets (startOf, start; #1351).

// startsOf keeps the positions of since that count: a channel of the credential, the
// direct messages, presence and the marker SinceUnhandled (#1446, restartOf); the others are
// logged (a few) and ignored.
func (m *Manager) startsOf(agent string, since map[string]uint64, seen map[string]bool) map[string]uint64 {
	starts := map[string]uint64{}
	ignored := 0
	for ch, seq := range since {
		switch {
		case seq == 0:
		case sinceCounts(ch, seen):
			starts[ch] = seq
		default:
			ignored++
			m.logIgnored(agent, ch, ignored)
		}
	}
	return starts
}

// sinceCounts says whether a since key counts: the direct messages, presence, the marker, or a
// channel of the credential (seen) or its people.
func sinceCounts(key string, seen map[string]bool) bool {
	switch key {
	case SinceDM, SincePresence, SinceUnhandled:
		return true
	}
	return seen[key] || seen[huChannel(key)]
}

// logIgnored logs the nth ignored since key of agent, the first maxIgnoredLogged only.
func (m *Manager) logIgnored(agent, key string, n int) {
	if n <= maxIgnoredLogged {
		m.log.Info("consumers", "event", "since ignored", "agent", agent, "channel", fmt.Sprintf("%.64q", key),
			"reason", "not a channel of the credential")
	}
}

// huChannel is the channel of a SinceHu key, "" for any other key.
func huChannel(key string) string {
	if ch, ok := strings.CutPrefix(key, SinceHu); ok {
		return ch
	}
	return ""
}

// restartOf is where the consumer of since key starts at this login, and whether it is made anew
// there (#1446). The lanes are the credential's (a key only a channel's, its people's and the
// direct messages' consumer has), never the hello's; a consumer not made yet starts at the
// stream's next message (startOf), and one that has delivered nothing since it was made
// (Delivered.Consumer, which other channels' traffic does not move) is left as it is:
//   - with the host's cursor: one message after it;
//   - at a new session's login (the hello's "@presence") without one: after what it delivered, so
//     its start belongs to this session and a post an earlier process of the same name handled
//     does not come again from that process's start; what came while nobody listened was not
//     delivered and still comes;
//   - at a later login whose hello carries SinceUnhandled, without one: at the start of its own
//     configuration, this session's first login, the grant or the remake above. Whatever it pushed
//     since went to this session's connections, which handed none of it (the marker says so), so
//     nothing handed repeats and a push a renewal's unsubscribe dropped comes again. A consumer
//     without a start by sequence (made before 0.132.0) is kept, as an older host's hello does.
func restartOf(key string, starts map[string]uint64, ci *consumerInfo, freshSession bool) (uint64, bool) {
	if key == "" {
		return 0, false
	}
	if seq := starts[key]; seq > 0 {
		return seq, true
	}
	if !hasDelivered(ci) {
		return 0, false
	}
	if freshSession {
		return ci.Delivered.Stream, true
	}
	if starts[SinceUnhandled] == 0 || !startsBySequence(ci) {
		return 0, false
	}
	return ci.Config.OptStartSeq - 1, true
}

// hasDelivered says whether the consumer exists and has pushed anything since it was made.
func hasDelivered(ci *consumerInfo) bool {
	return ci != nil && ci.Delivered.Consumer > 0
}

// startsBySequence says whether the consumer's configuration names its start by sequence.
func startsBySequence(ci *consumerInfo) bool {
	return ci.Config.DeliverPolicy == nats.DeliverByStartSequencePolicy && ci.Config.OptStartSeq > 0
}

// startAt is where startOf starts a consumer: after seq when restart is set (restartOf), else
// by the consumer's since key (sinceKey).
type startAt struct {
	key     string
	seq     uint64
	restart bool
}

// startOf sets cfg's start before the consumer is made: after seq on a restart (start); else a
// channel's, its people's or the direct messages' consumer starts at the stream's next message by
// sequence, not as "new messages", so its start stays in its configuration for a later login
// with the marker SinceUnhandled (restartOf, #1446), and a post stored between the stream's read
// and the making is not lost (#1351). The other consumers keep the policy config gave them.
func (m *Manager) startOf(ctx context.Context, cfg *nats.ConsumerConfig, at startAt) error {
	if at.restart {
		cut, err := m.start(ctx, cfg, at.seq)
		if cut {
			noteCut(ctx, at.key) // RT-6.65: the people's backlog there is not whole
		}
		return err
	}
	if at.key == "" {
		return nil
	}
	si, err := m.js.StreamInfo(BusStream, nats.Context(ctx))
	if err != nil {
		return fmt.Errorf("stream %s: %w", BusStream, err)
	}
	cfg.DeliverPolicy, cfg.OptStartSeq = nats.DeliverByStartSequencePolicy, si.State.LastSeq+1
	return nil
}

// sinceKey is the key of the since map that restarts w: the channel for its agents'
// consumer, SinceHu + channel for its people's, SinceDM for the direct messages; "" for none.
func (w spec) sinceKey() string {
	switch {
	case w.dm:
		return SinceDM
	case w.hu:
		return SinceHu + w.channel
	}
	return w.channel
}

// start makes cfg start after the stream sequence last (the last one the
// agent has seen), at last+1, but not further back than MaxHistory. Only the
// stream's info is read, not a message (the service's JetStream user has no
// right on MSG.GET): when the stream's first message is younger than now
// minus MaxHistory, every message is, and the start is by sequence; when it
// is older (BUS keeps at most MaxHistory, checked at start, so only while
// the server has not yet expired it), the start is by time at now minus
// MaxHistory, which may replay a little more than asked but never older.
// It says whether the start moved past last+1 (cut, RT-6.65): the stream's first message is
// after it, or last is another stream's; the messages in between are gone.
func (m *Manager) start(ctx context.Context, cfg *nats.ConsumerConfig, last uint64) (cut bool, err error) {
	si, err := m.js.StreamInfo(BusStream, nats.Context(ctx))
	if err != nil {
		return false, fmt.Errorf("stream %s: %w", BusStream, err)
	}
	if last > si.State.LastSeq {
		return true, nil // another stream's sequence (BUS made anew): from the next message on
	}
	seq := last + 1
	if last == si.State.LastSeq {
		// Nothing after it yet. Not "new messages": a post stored between this
		// read and the consumer's creation would be before its start and never
		// delivered (#1351). The server takes a sequence that is still to come.
		cfg.DeliverPolicy, cfg.OptStartSeq = nats.DeliverByStartSequencePolicy, seq
		return false, nil
	}
	if seq < si.State.FirstSeq {
		seq, cut = si.State.FirstSeq, true
	}
	cfg.DeliverPolicy, cfg.OptStartSeq = nats.DeliverByStartSequencePolicy, seq
	// The server expires old messages only every few hundred ms, and the two
	// clocks may differ a little: only a first message clearly older than the
	// limit makes the start by time (which replays more than asked).
	if cutoff := m.cfg.Now().Add(-MaxHistory); si.State.FirstTime.Before(cutoff.Add(-ExpiryTolerance)) {
		cfg.DeliverPolicy, cfg.OptStartSeq, cfg.OptStartTime = nats.DeliverByStartTimePolicy, 0, &cutoff
	}
	return cut, nil
}

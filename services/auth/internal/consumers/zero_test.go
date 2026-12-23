package consumers

import (
	"log/slog"
	"maps"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// loginSince is one credential of agent-a in dev (and the further channels) with the hello's since.
func (l *raceLab) loginSince(since map[string]uint64, more ...string) {
	l.t.Helper()
	if err := l.m.Reconcile(l.ctx, "agent-a", "alice", "alice", append([]string{"dev"}, more...), "dev", since); err != nil {
		l.t.Fatal(err)
	}
}

// unhandled is a later login's since with the marker (#1446).
func unhandled(more map[string]uint64) map[string]uint64 {
	out := map[string]uint64{SinceUnhandled: 1}
	maps.Copy(out, more)
	return out
}

func (l *raceLab) created(name string) time.Time {
	l.t.Helper()
	ci, err := l.m.js.ConsumerInfo(BusStream, name)
	if err != nil {
		ci, err = l.m.js.ConsumerInfo(PresenceStream, name)
	}
	if err != nil {
		l.t.Fatal(err)
	}
	return ci.Created
}

// #1446 (RT-6.35 step 3): the marker is kept as a start of its own; a 0 counts for no key.
func TestTheMarkerIsKeptAndAZeroCountsForNoKey1446(t *testing.T) {
	m := &Manager{log: slog.New(slog.DiscardHandler)}
	got := m.startsOf("a1", map[string]uint64{SinceUnhandled: 1, "home": 0, SinceHu + "home": 0, SinceDM: 0},
		map[string]bool{"home": true})
	if want := map[string]uint64{SinceUnhandled: 1}; !maps.Equal(got, want) {
		t.Fatalf("starts %v, want %v", got, want)
	}
}

// #1446: a channel's consumer made without a cursor starts by sequence at the stream's next
// message, so its start is in its configuration; nothing from before it comes.
func TestAConsumerMadeWithoutACursorStartsBySequence1446(t *testing.T) {
	l := newRaceLab(t)
	l.post("dev", "before")
	last := l.last()
	l.loginSince(map[string]uint64{SincePresence: 1})
	ci, err := l.m.js.ConsumerInfo(BusStream, "agent-a_ch_dev")
	if err != nil {
		t.Fatal(err)
	}
	if ci.Config.DeliverPolicy != nats.DeliverByStartSequencePolicy || ci.Config.OptStartSeq != last+1 {
		t.Fatalf("start %v %d, want by sequence at %d", ci.Config.DeliverPolicy, ci.Config.OptStartSeq, last+1)
	}
	l.want("")
	l.post("dev", "after")
	l.want("after")
}

// #1446 (RT-6.36 step 2): the consumer pushed a post that never reached the host (dropped at a
// renewal's unsubscribe); the host handled nothing in that channel, so its next login of the same
// session names no cursor for it and carries the marker: the consumer is made anew at its own
// start, so the post comes again, and nothing from before that start. With a cursor nothing
// repeats.
func TestTheMarkerRestartsALaneWithoutACursorAtItsStart1446(t *testing.T) {
	l := newRaceLab(t)
	l.post("dev", "before")
	l.loginSince(map[string]uint64{SincePresence: 1})
	seq := l.post("dev", "dropped")
	l.want("dropped") // pushed and counted delivered, but the host never got it
	l.loginSince(unhandled(nil))
	l.want("dropped")
	l.loginSince(unhandled(map[string]uint64{"dev": seq}))
	l.want("")
	l.post("dev", "next")
	l.want("next")
}

// #1446: the marker with "@presence" (a new session) keeps the consumer and its position: what
// the previous process got does not come again.
func TestANewSessionWinsOverTheMarker1446(t *testing.T) {
	l := newRaceLab(t)
	l.loginSince(map[string]uint64{SincePresence: 1})
	l.post("dev", "seen")
	l.want("seen")
	l.loginSince(unhandled(map[string]uint64{SincePresence: 1}))
	l.want("")
}

// #1446: a consumer an older login service made with new messages has no start by sequence: the
// marker keeps it and its position, as before.
func TestTheMarkerKeepsAConsumerWithoutAStartBySequence1446(t *testing.T) {
	l := newRaceLab(t)
	l.loginSince(map[string]uint64{SincePresence: 1})
	ci, err := l.m.js.ConsumerInfo(BusStream, "agent-a_ch_dev")
	if err != nil {
		t.Fatal(err)
	}
	cfg := ci.Config
	cfg.DeliverPolicy, cfg.OptStartSeq = nats.DeliverNewPolicy, 0
	if err := l.m.js.DeleteConsumer(BusStream, cfg.Durable); err != nil {
		t.Fatal(err)
	}
	if _, err := l.m.js.AddConsumer(BusStream, &cfg); err != nil {
		t.Fatal(err)
	}
	l.post("dev", "seen")
	l.want("seen")
	l.loginSince(unhandled(nil))
	l.want("")
}

// #1446: a channel this login grants, which the host does not know yet, starts at its own start,
// the grant: nothing said before it comes, what comes after does, and the marker at the next login
// brings again only what its consumer pushed since.
func TestAChannelGrantedWithTheMarkerStartsAtTheGrant1446(t *testing.T) {
	l := newRaceLab(t)
	ops, err := l.nc.SubscribeSync(DeliverPrefix + ".agent-a.ch.ops")
	if err != nil {
		t.Fatal(err)
	}
	l.loginSince(map[string]uint64{SincePresence: 1})
	l.post("ops", "before the grant")
	l.loginSince(unhandled(nil), "ops")
	l.post("ops", "after the grant")
	for _, want := range []string{"after the grant", "after the grant"} {
		msg, err := ops.NextMsg(2 * time.Second)
		if err != nil || string(msg.Data) != want {
			t.Fatalf("ops delivered %v %v, want %q", msg, err, want)
		}
		l.loginSince(unhandled(nil), "ops") // pushed, never handed: it comes once more
	}
}

// #1446: the marker restarts only a channel's, its people's and the direct messages' consumer; the
// presence consumer of a running session stays as it was.
func TestTheMarkerLeavesThePresenceConsumer1446(t *testing.T) {
	l := newRaceLab(t)
	l.loginSince(map[string]uint64{SincePresence: 1})
	presence, dev, dm := l.created("agent-a_presence"), l.created("agent-a_ch_dev"), l.created("agent-a_dm")
	l.loginSince(unhandled(nil))
	if !l.created("agent-a_presence").Equal(presence) {
		t.Error("the marker made the presence consumer anew")
	}
	if l.created("agent-a_ch_dev").Equal(dev) || l.created("agent-a_dm").Equal(dm) {
		t.Error("the marker did not make the lanes anew")
	}
}

// #1446: an older host's later hello has no marker: the consumer is kept with its position, as
// before (a post dropped at its renewal stays lost, which only the marker repairs).
func TestWithoutTheMarkerTheConsumerIsKept1446(t *testing.T) {
	l := newRaceLab(t)
	l.loginSince(map[string]uint64{SincePresence: 1})
	dev := l.created("agent-a_ch_dev")
	l.post("dev", "dropped")
	l.want("dropped")
	l.loginSince(nil)
	if !l.created("agent-a_ch_dev").Equal(dev) {
		t.Error("a hello without the marker made the consumer anew")
	}
	l.want("")
}

package consumers

import (
	"log/slog"
	"maps"
	"testing"

	"github.com/nats-io/nats.go"
)

// loginSince is one credential of agent-a in dev with the hello's since.
func (l *raceLab) loginSince(since map[string]uint64) {
	l.t.Helper()
	if err := l.m.Reconcile(l.ctx, "agent-a", "alice", "alice", []string{"dev"}, "dev", since); err != nil {
		l.t.Fatal(err)
	}
}

// #1446 (RT-6.36 step 2): a 0 counts for a channel's, its people's and the direct messages'
// consumer of the credential; a 0 for any other key is dropped, as before.
func TestAZeroCountsForTheLanesOfTheCredential1446(t *testing.T) {
	m := &Manager{log: slog.New(slog.DiscardHandler)}
	got := m.startsOf("a1", map[string]uint64{"home": 0, SinceHu + "home": 0, SinceDM: 0, "other": 0,
		SinceHu + "other": 0, SincePresence: 0}, map[string]bool{"home": true})
	want := map[string]uint64{"home": 0, SinceHu + "home": 0, SinceDM: 0}
	if !maps.Equal(got, want) {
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
// renewal's unsubscribe); the host handled nothing in that channel and says 0 at its next login of
// the same session: the consumer is made anew at its own start, so the post comes again, and
// nothing from before that start. With a cursor nothing repeats.
func TestAZeroOfTheSameSessionRestartsAtTheConsumersStart1446(t *testing.T) {
	l := newRaceLab(t)
	l.post("dev", "before")
	l.loginSince(map[string]uint64{SincePresence: 1})
	seq := l.post("dev", "dropped")
	l.want("dropped") // pushed and counted delivered, but the host never got it
	l.loginSince(map[string]uint64{"dev": 0})
	l.want("dropped")
	l.loginSince(map[string]uint64{"dev": seq})
	l.want("")
	l.post("dev", "next")
	l.want("next")
}

// #1446: a 0 of a new session of the same name (the hello's "@presence") keeps the consumer and
// its position: what the previous process got does not come again.
func TestAZeroOfANewSessionKeepsThePosition1446(t *testing.T) {
	l := newRaceLab(t)
	l.loginSince(map[string]uint64{SincePresence: 1})
	l.post("dev", "seen")
	l.want("seen")
	l.loginSince(map[string]uint64{SincePresence: 1, "dev": 0})
	l.want("")
}

// #1446: a consumer an older login service made with new messages has no start by sequence: a 0
// keeps it and its position, as before.
func TestAZeroKeepsAConsumerWithoutAStartBySequence1446(t *testing.T) {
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
	l.loginSince(map[string]uint64{"dev": 0})
	l.want("")
}

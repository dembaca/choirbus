package consumers

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// postingJS stores a post right before a channel's consumer is made, so after
// Manager.start read the stream: the moment of #1351, on a real server.
type postingJS struct {
	nats.JetStreamContext
	name string
	post func()
}

func (p *postingJS) AddConsumer(stream string, cfg *nats.ConsumerConfig, opts ...nats.JSOpt) (*nats.ConsumerInfo, error) {
	if cfg.Durable == p.name && p.post != nil {
		p.post()
		p.post = nil
	}
	return p.JetStreamContext.AddConsumer(stream, cfg, opts...)
}

// raceLab is a Manager with the bus's streams on an embedded server, and the
// messages delivered to agent-a on the channel dev.
type raceLab struct {
	t   *testing.T
	m   *Manager
	nc  *nats.Conn
	ctx context.Context
	sub *nats.Subscription
}

func newRaceLab(t *testing.T) *raceLab {
	t.Helper()
	nc := embedded(t)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence"})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	t.Cleanup(cancel)
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
	sub, err := nc.SubscribeSync(DeliverPrefix + ".agent-a.ch.dev")
	if err != nil {
		t.Fatal(err)
	}
	return &raceLab{t: t, m: m, nc: nc, ctx: ctx, sub: sub}
}

// last is the stream's newest sequence.
func (l *raceLab) last() uint64 {
	l.t.Helper()
	si, err := l.m.js.StreamInfo(BusStream)
	if err != nil {
		l.t.Fatal(err)
	}
	return si.State.LastSeq
}

// post stores a post in the channel and returns its sequence once it is in the
// stream (BUS sends no PubAck).
func (l *raceLab) post(channel, text string) uint64 {
	l.t.Helper()
	want := l.last() + 1
	if err := l.nc.Publish("bus.ch."+channel+".agent-b", []byte(text)); err != nil {
		l.t.Fatal(err)
	}
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(2 * time.Millisecond) {
		if l.last() >= want {
			return want
		}
	}
	l.t.Fatalf("%q is not in the stream", text)
	return 0
}

// login is one credential of agent-a that has seen dev up to seen; between
// runs after the service read the stream and before dev's consumer is made.
func (l *raceLab) login(seen uint64, between func()) {
	l.t.Helper()
	real := l.m.js
	l.m.js = &postingJS{JetStreamContext: real, name: "agent-a_ch_dev", post: between}
	defer func() { l.m.js = real }()
	l.loginSince(map[string]uint64{"dev": seen})
}

// reconnected runs a login as a host makes it: sub's connection is closed before, so nothing is
// bound and the login pauses nothing (pausedIfBound), and the new one subscribes after.
func (l *raceLab) reconnected(sub **nats.Subscription, login func()) {
	l.t.Helper()
	deliver := (*sub).Subject
	if (*sub).IsValid() { // else its process had ended
		if err := (*sub).Unsubscribe(); err != nil {
			l.t.Fatal(err)
		}
	}
	if err := l.nc.Flush(); err != nil {
		l.t.Fatal(err)
	}
	login()
	again, err := l.nc.SubscribeSync(deliver)
	if err != nil {
		l.t.Fatal(err)
	}
	*sub = again
}

// delivered are the messages delivered until none comes for a moment.
func (l *raceLab) delivered() string {
	var got []string
	for {
		msg, err := l.sub.NextMsg(300 * time.Millisecond)
		if err != nil {
			return strings.Join(got, " ")
		}
		got = append(got, string(msg.Data))
	}
}

func (l *raceLab) want(want string) {
	l.t.Helper()
	if got := l.delivered(); got != want {
		l.t.Fatalf("delivered %q, want %q", got, want)
	}
}

// #1351 (RT-6.35 step 3): the agent has seen the stream's newest post, and one
// more is stored after the service read the stream and before the consumer is
// made. It is delivered, once, at this login and at the next, and nothing the
// agent has seen comes again.
func TestAPostStoredWhileTheConsumerIsMadeIsDelivered(t *testing.T) {
	l := newRaceLab(t)
	l.post("dev", "seen1")
	seen := l.post("dev", "seen2")
	l.login(seen, func() { seen = l.post("dev", "between") })
	l.want("between")
	seen = l.post("dev", "after")
	l.want("after")
	l.login(seen, nil) // the next renewal, with nothing new
	l.want("")
	l.post("dev", "later")
	l.want("later")
}

// #1351: what is stored in that moment in a channel the agent does not read is
// not delivered, and the agent's own next post is.
func TestAnotherChannelsPostInThatMomentIsNotDelivered(t *testing.T) {
	l := newRaceLab(t)
	seen := l.post("dev", "seen")
	l.login(seen, func() { l.post("ops", "elsewhere") })
	l.post("dev", "after")
	l.want("after")
}

// RT-6.35 step 3: a sequence past the stream's last one is another stream's (BUS
// made anew): the consumer starts with new messages, never at that sequence,
// before which every post would be lost.
func TestASequencePastTheLastStartsWithNewMessages(t *testing.T) {
	l := newRaceLab(t)
	seen := l.post("dev", "old")
	l.login(seen+1000, nil)
	l.post("dev", "new")
	l.want("new")
}

// RT-6.35 step 3: an agent that has seen the newest post of a stream whose first
// message is older than MaxHistory gets nothing replayed.
func TestNothingIsReplayedToAnAgentThatSawTheNewest(t *testing.T) {
	l := newRaceLab(t)
	l.post("dev", "old")
	seen := l.post("dev", "newest")
	l.m.cfg.Now = func() time.Time { return time.Now().Add(MaxHistory + time.Hour) }
	l.login(seen, func() { l.post("dev", "between") })
	l.want("between")
}

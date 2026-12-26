package consumers

import (
	"log/slog"
	"maps"
	"strings"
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
	presence, dev := l.created("agent-a_presence"), l.created("agent-a_ch_dev")
	l.post("dev", "dropped")
	l.want("dropped")
	l.loginSince(unhandled(nil))
	if !l.created("agent-a_presence").Equal(presence) {
		t.Error("the marker made the presence consumer anew")
	}
	if l.created("agent-a_ch_dev").Equal(dev) {
		t.Error("the marker did not make the lane that delivered anew")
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

// lane is one of agent-a's lanes in dev: where a post to it is published and where it is delivered.
type lane struct{ key, consumer, publish, deliver string }

var lanes = []lane{
	{"dev", "agent-a_ch_dev", "bus.ch.dev.agent-b", DeliverPrefix + ".agent-a.ch.dev"},
	{SinceHu + "dev", "agent-a_hu_dev", "bus.hu.dev.anna", DeliverPrefix + ".agent-a.hu.dev"},
	{SinceDM, "agent-a_dm", "bus.dm.agent-a.agent-b", DeliverPrefix + ".agent-a.dm"},
}

// laneLab is a raceLab with a subscription of its own on one lane, which a process's end drops.
type laneLab struct {
	*raceLab
	ln  lane
	sub *nats.Subscription
}

func newLaneLab(t *testing.T, ln lane) *laneLab {
	l := &laneLab{raceLab: newRaceLab(t), ln: ln}
	if err := l.raceLab.sub.Unsubscribe(); err != nil { // the lab's own listener on dev: the lane's alone listens
		t.Fatal(err)
	}
	l.listen()
	return l
}

func (l *laneLab) listen() {
	l.t.Helper()
	sub, err := l.nc.SubscribeSync(l.ln.deliver)
	if err != nil {
		l.t.Fatal(err)
	}
	l.sub = sub
}

// end is a process's end: nobody listens on the lane until listen.
func (l *laneLab) end() {
	l.t.Helper()
	if err := l.sub.Unsubscribe(); err != nil {
		l.t.Fatal(err)
	}
	if err := l.nc.Flush(); err != nil {
		l.t.Fatal(err)
	}
}

// send stores a post on the lane and returns its sequence.
func (l *laneLab) send(text string) uint64 {
	l.t.Helper()
	want := l.last() + 1
	if err := l.nc.Publish(l.ln.publish, []byte(text)); err != nil {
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

func (l *laneLab) got(want string) {
	l.t.Helper()
	var got []string
	for {
		msg, err := l.sub.NextMsg(300 * time.Millisecond)
		if err != nil {
			break
		}
		got = append(got, string(msg.Data))
	}
	if g := strings.Join(got, " "); g != want {
		l.t.Fatalf("%s delivered %q, want %q", l.ln.key, g, want)
	}
}

// #1446 (the coordinator's case): a post an earlier process of the same session name handled does
// not come again at the next process's first renewal with the marker, on any lane: the new
// session's login made the consumer anew after what it had delivered.
func TestAPostAnEarlierProcessHandledDoesNotComeAgain1446(t *testing.T) {
	for _, ln := range lanes {
		t.Run(ln.consumer, func(t *testing.T) {
			l := newLaneLab(t, ln)
			l.loginSince(map[string]uint64{SincePresence: 1})
			l.send("handled by process 1")
			l.got("handled by process 1")
			l.end()
			l.listen()
			l.loginSince(map[string]uint64{SincePresence: 1})
			l.got("")
			l.loginSince(unhandled(nil))
			l.got("")
		})
	}
}

// #1446: posts stored between two processes, while nobody listened, were not delivered: the new
// session gets them exactly once, and a drop after the new session's remake brings back only what
// came since that remake.
func TestPostsBetweenTwoProcessesComeOnce1446(t *testing.T) {
	for _, ln := range lanes {
		t.Run(ln.consumer, func(t *testing.T) {
			l := newLaneLab(t, ln)
			l.loginSince(map[string]uint64{SincePresence: 1})
			l.send("handled by process 1")
			l.got("handled by process 1")
			l.end()
			l.send("between 1")
			seq := l.send("between 2")
			l.listen()
			l.loginSince(map[string]uint64{SincePresence: 1})
			l.got("between 1 between 2")
			l.loginSince(map[string]uint64{ln.key: seq}) // handed: the cursor
			l.got("")
			// after the remake at the new session's position: a drop comes again, nothing older
			l.loginSince(map[string]uint64{SincePresence: 1})
			l.got("")
			l.send("dropped")
			l.got("dropped")
			l.loginSince(unhandled(nil))
			l.got("dropped")
		})
	}
}

// #1446: a lane that delivered nothing since it was made is left alone by the marker, however much
// the other channels carry (Delivered.Consumer counts its own deliveries only).
func TestTrafficInOtherChannelsRemakesNothing1446(t *testing.T) {
	l := newRaceLab(t)
	l.loginSince(map[string]uint64{SincePresence: 1})
	before := map[string]time.Time{}
	for _, ln := range lanes {
		before[ln.consumer] = l.created(ln.consumer)
	}
	for i := 0; i < 5; i++ {
		l.post("ops", "elsewhere")
	}
	l.loginSince(unhandled(nil))
	l.loginSince(unhandled(map[string]uint64{SincePresence: 1}))
	for _, ln := range lanes {
		if !l.created(ln.consumer).Equal(before[ln.consumer]) {
			t.Errorf("%s was made anew", ln.consumer)
		}
	}
}

// #1446 at rollout: a consumer an older login service made with new messages is converted at the
// session's next start (its "@presence" login), once it has delivered anything: made anew by
// sequence after what it delivered, so nothing handed comes again, and from then on the marker
// brings back a dropped push. One that delivered nothing stays as it was.
func TestAnOlderServicesConsumerIsConvertedAtTheNextSessionStart1446(t *testing.T) {
	l := newRaceLab(t)
	l.loginSince(map[string]uint64{SincePresence: 1})
	l.madeWithNewMessages("agent-a_ch_dev", "agent-a_dm")
	seq := l.post("dev", "handled before the upgrade")
	l.want("handled before the upgrade")
	l.nextProcess(map[string]uint64{SincePresence: 1}) // the agent's next start
	l.wantStart("agent-a_ch_dev", nats.DeliverByStartSequencePolicy, seq+1)
	l.wantStart("agent-a_dm", nats.DeliverNewPolicy, 0) // quiet: left as it was
	l.want("")
	l.post("dev", "dropped")
	l.want("dropped")
	l.loginSince(unhandled(nil))
	l.want("dropped")
}

// nextProcess is the agent's next start as a new process: the old one's subscription ended
// cleanly, so nothing is bound and the login pauses nothing (#1401); then the new one subscribes.
func (l *raceLab) nextProcess(since map[string]uint64) {
	l.t.Helper()
	if err := l.sub.Unsubscribe(); err != nil {
		l.t.Fatal(err)
	}
	_ = l.nc.Flush()
	l.loginSince(since)
	sub, err := l.nc.SubscribeSync(DeliverPrefix + ".agent-a.ch.dev")
	if err != nil {
		l.t.Fatal(err)
	}
	l.sub = sub
}

// madeWithNewMessages makes the consumers anew as an older login service did: new messages.
func (l *raceLab) madeWithNewMessages(names ...string) {
	l.t.Helper()
	for _, name := range names {
		ci, err := l.m.js.ConsumerInfo(BusStream, name)
		if err != nil {
			l.t.Fatal(err)
		}
		cfg := ci.Config
		cfg.DeliverPolicy, cfg.OptStartSeq = nats.DeliverNewPolicy, 0
		if err := l.m.js.DeleteConsumer(BusStream, name); err != nil {
			l.t.Fatal(err)
		}
		if _, err := l.m.js.AddConsumer(BusStream, &cfg); err != nil {
			l.t.Fatal(err)
		}
	}
}

// wantStart checks a consumer's start policy and sequence.
func (l *raceLab) wantStart(name string, policy nats.DeliverPolicy, seq uint64) {
	l.t.Helper()
	ci, err := l.m.js.ConsumerInfo(BusStream, name)
	if err != nil {
		l.t.Fatal(err)
	}
	if ci.Config.DeliverPolicy != policy || ci.Config.OptStartSeq != seq {
		l.t.Fatalf("%s starts %v %d, want %v %d", name, ci.Config.DeliverPolicy, ci.Config.OptStartSeq, policy, seq)
	}
}

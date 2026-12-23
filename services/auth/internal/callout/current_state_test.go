package callout

// #1350, #1361: an agent's trust objects (RT-6.54 step 3), its home's goal record (RT-6.46 step 4)
// and the people's key lists (RT-6.55) are AckNone consumers that replay the current state only
// when they are made. A record published while the host's old connection is dead but still
// counted alive goes to the dead socket and counts as delivered; a kept consumer never sends it
// again. So the login service makes the three anew at every login: after a lost connection paused
// until the new connection has subscribed (RT-6.35 step 3a), at a scheduled renewal unpaused while
// the old connection lives. The rig is lost_posts_test.go's: a real server, the real callout and
// consumer manager, an old connection frozen by its dialer.

import (
	"testing"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"
)

// stateCase is one of the three consumers: its stream, the subject a record comes in on, the
// consumer's and the deliver subject's suffix.
type stateCase struct {
	name, stream, subject, consumer, deliver string
}

var stateCases = []stateCase{
	{name: "trust", stream: "TRUST", subject: "trust.home.ann~k", consumer: "_trust", deliver: ".trust"},
	{name: "goals", stream: "GOALS", subject: "goals.home.v1", consumer: "_goals", deliver: ".goals"},
	{name: "keys", stream: "KEYS", subject: "presence_keys.ann~k.v1", consumer: "_keys", deliver: ".keys"},
}

// publishIn stores a message on stream and returns its stream sequence.
func (c *cl) publishIn(stream, subject, data string) uint64 {
	c.t.Helper()
	before := c.last(stream)
	if err := c.nc.Publish(subject, []byte(data)); err != nil {
		c.t.Fatal(err)
	}
	_ = c.nc.Flush()
	waitFor(c.t, "stored in "+stream, func() bool { return c.last(stream) > before })
	return c.last(stream)
}

// stateRun logs in connection A, has it receive r1, then publishes r2 ("the end", the newer goal,
// the newer key list) while A is frozen (lost) or alive (a scheduled renewal), logs in B for the
// same agent with the hello's Lost as said, and returns what B, and A when alive, received from
// B's login on, within the pause and 2 s; and whether the remade consumer was paused.
func stateRun(t *testing.T, tc stateCase, lost bool) (got []*nats.Msg, paused bool, c *cl, b *agent) {
	c = lostLab(t)
	host := newHost()
	d := &freezeDialer{}
	a, err := c.loginVia("alice", host, Hello{Home: "home"}, d)
	if err != nil {
		t.Fatal(err)
	}
	deliver := "deliver." + a.name + tc.deliver
	ach := c.listen(a, deliver)
	c.publishIn(tc.stream, tc.subject, "r1")
	if m := take(ach, 500*time.Millisecond); !onlyOn(m, "r1", deliver) {
		t.Fatalf("A: r1 not delivered on %s: %d messages", deliver, len(m))
	}
	if lost {
		d.conn.frozen.Store(true)
	}
	c.publishIn(tc.stream, tc.subject, "r2")
	if !lost {
		if m := take(ach, 500*time.Millisecond); !onlyOn(m, "r2", deliver) {
			t.Fatalf("A alive: r2 not delivered live: %d messages", len(m))
		}
	}
	if b, err = c.loginVia("alice", host, Hello{Home: "home", Lost: lost}, &freezeDialer{}); err != nil {
		t.Fatal(err)
	}
	until, _ := c.pausedIn(tc.stream, b.name+tc.consumer)
	bch := c.listen(b, deliver)
	got = take(bch, lostPause+2*time.Second)
	if !lost {
		got = append(got, take(ach, 100*time.Millisecond)...)
	}
	return got, !until.IsZero(), c, b
}

// mustLogin logs owner in and fails the test when the login fails.
func (c *cl) mustLogin(owner string, host nkeys.KeyPair, hello Hello) *agent {
	c.t.Helper()
	a, err := c.login(owner, host, hello)
	if err != nil {
		c.t.Fatal(err)
	}
	return a
}

// #1350, #1361, fixed: after a lost connection the record published while the old one was dead
// arrives at the new connection's login, the consumer made anew paused; the presence consumer
// of the same login is not paused.
func TestTheCurrentStateArrivesAfterALostConnection1350(t *testing.T) {
	for _, tc := range stateCases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			checkStateAfterALoss(t, tc)
		})
	}
}

// checkStateAfterALoss is one case of TestTheCurrentStateArrivesAfterALostConnection1350.
func checkStateAfterALoss(t *testing.T, tc stateCase) {
	got, paused, c, b := stateRun(t, tc, true)
	if !has(got, "r2") {
		t.Fatalf("#1350 %s: B did not receive r2 after a lost connection: %d messages", tc.name, len(got))
	}
	if n := count(got, "r2"); n != 1 {
		t.Fatalf("%s: r2 %d times", tc.name, n)
	}
	if tc.name == "trust" && !has(got, "r1") {
		t.Fatal("trust: the replay lacks r1: the trust objects are read from the stream's start")
	}
	if !paused {
		t.Fatalf("%s: the consumer made at a login after a lost connection is not paused", tc.name)
	}
	c.presenceUnpaused(b)
}

// presenceUnpaused fails unless b's presence consumer exists and is not paused.
func (c *cl) presenceUnpaused(b *agent) {
	c.t.Helper()
	if until, created := c.pausedIn("PRESENCE", b.name+"_presence"); created.IsZero() || !until.IsZero() {
		c.t.Fatalf("the presence consumer: created %v, paused until %v", created, until)
	}
}

// At a scheduled renewal the consumers are made anew unpaused, and the current state arrives
// at once: on the old connection, which still reads, or on the new one (RT-6.54 step 3: the
// host counts it on whichever).
func TestTheCurrentStateArrivesAtARenewal1350(t *testing.T) {
	for _, tc := range stateCases {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			checkStateAtARenewal(t, tc)
		})
	}
}

// checkStateAtARenewal is one case of TestTheCurrentStateArrivesAtARenewal1350.
func checkStateAtARenewal(t *testing.T, tc stateCase) {
	got, paused, _, _ := stateRun(t, tc, false)
	if paused {
		t.Fatalf("%s: a renewal made the consumer paused", tc.name)
	}
	if !has(got, "r2") {
		t.Fatalf("#1350 %s: a renewal brought no replay of the current state: %d messages", tc.name, len(got))
	}
}

// The three are made anew at every login, a renewal without since or lost included; the
// channel's consumer is kept.
func TestTheStateConsumersAreMadeAnewAtEveryLogin1350(t *testing.T) {
	c := lostLab(t)
	host := newHost()
	a := c.mustLogin("alice", host, Hello{Home: "home"})
	before := c.stateCreated(a)
	ch := c.createdAt(a, "BUS", "_ch_home")
	for i := range 2 {
		c.mustLogin("alice", host, Hello{Home: "home"})
		now := c.stateCreated(a)
		allNewer(t, i+2, before, now)
		before = now
	}
	if got := c.createdAt(a, "BUS", "_ch_home"); !got.Equal(ch) {
		t.Fatalf("a renewal made the channel's consumer anew: %v -> %v", ch, got)
	}
}

// createdAt is when a's consumer with the suffix on stream was made; it fails when there is none.
func (c *cl) createdAt(a *agent, stream, consumer string) time.Time {
	c.t.Helper()
	ci := c.info(stream, a.name+consumer)
	if ci == nil {
		c.t.Fatalf("no consumer %s%s", a.name, consumer)
	}
	return ci.Created
}

// stateCreated is when each of a's three state consumers was made, by the case's name.
func (c *cl) stateCreated(a *agent) map[string]time.Time {
	c.t.Helper()
	created := map[string]time.Time{}
	for _, tc := range stateCases {
		created[tc.name] = c.createdAt(a, tc.stream, tc.consumer)
	}
	return created
}

// allNewer fails unless each state consumer of now was made after its time in before.
func allNewer(t *testing.T, login int, before, now map[string]time.Time) {
	t.Helper()
	for _, tc := range stateCases {
		if !now[tc.name].After(before[tc.name]) {
			t.Fatalf("login %d: %s not made anew (%v -> %v)", login, tc.name, before[tc.name], now[tc.name])
		}
	}
}

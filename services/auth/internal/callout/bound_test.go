package callout

// #1401 (RT-6.35 step 3a): a host process that died without closing its connection (power cut,
// frozen machine, network gone) leaves its push subscriptions bound while the server still counts
// the connection alive. A new session of the same agent then logs in, its hello with "@presence"
// and without `lost`. The presence consumer (the session's own attestation), the key-list and the
// trust-object consumers it made anew delivered to the dead connection alone, before the new
// process subscribed, and the key list's second write after the login came before that subscribe
// too: the new session had none of them until its next credential. Now a new session's login makes
// a consumer whose old one is still bound (PushBound) anew paused, as after `lost`; one whose old
// connection was closed starts unpaused, as before. Any other login does so for the lanes of posts
// alone (the last test). The rig is lost_posts_test.go's freeze on
// keysrecord_test.go's lab, with the real directory's key list and attestation.

import (
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// boundConsumers are the three consumers the tests look at: stream and suffix.
var boundConsumers = []struct{ stream, suffix string }{
	{"PRESENCE", "_presence"}, {"TRUST", "_trust"}, {"KEYS", "_keys"},
}

// sessionSubs are an agent's deliver subjects, as natsbus._open subscribes them.
func sessionSubs(agent string) []string {
	var out []string
	for _, s := range []string{".ch.home", ".hu.home", ".dm", ".presence", ".goals", ".trust", ".keys"} {
		out = append(out, "deliver."+agent+s)
	}
	return out
}

// boundLab is keysLab with the lab's short PauseAfterLoss and the pauses lifted at their end as in
// the service, ann's key list in the directory and a trust object for her in TRUST.
func boundLab(t *testing.T) *cl {
	c, dir := keysLab(t)
	mgr, err := consumers.New(c.nc, consumers.Config{Bus: "bus", Presence: "presence", Log: slogTo(c.logs), PauseAfterLoss: lostPause})
	if err != nil {
		t.Fatal(err)
	}
	if err := mgr.EnsureStreams(ctx5(t)); err != nil {
		t.Fatal(err)
	}
	c.svc.SetConsumers(mgr)
	c.liftPauses(mgr)
	if _, err := dir.PutPersonKeys(ctx5(t), annKeys(), 0); err != nil {
		t.Fatal(err)
	}
	c.publishIn("TRUST", "trust.home.ann~k", "r1")
	return c
}

// newSessionAfter logs in A as a new session with all its deliver subjects subscribed, then
// freezes A (its socket open, reading nothing) or closes it and waits until the server dropped
// it, and logs in B as a new session of the same agent, without lost. It returns the agent's
// name and B's subscription, made right after B's login as natsbus._open makes it.
func newSessionAfter(t *testing.T, c *cl, frozen bool) (string, chan *nats.Msg) {
	host, d := newHost(), &freezeDialer{}
	fresh := map[string]uint64{consumers.SincePresence: 1}
	a, err := c.loginVia("ann", host, Hello{Home: "home", Since: fresh}, d)
	if err != nil {
		t.Fatal(err)
	}
	for n := range c.js.ConsumerNames("KEYS") {
		a.name = strings.TrimSuffix(n, "_keys")
	}
	ach := c.listen(a, sessionSubs(a.name)...)
	if got := take(ach, 500*time.Millisecond); len(got) == 0 {
		t.Fatal("A received nothing at its login")
	}
	if frozen {
		d.conn.frozen.Store(true)
	} else {
		n := c.srv.NumClients()
		a.nc.Close()
		waitFor(t, "A gone", func() bool { return c.srv.NumClients() < n })
	}
	b, err := c.loginVia("ann", host, Hello{Home: "home", Since: fresh}, &freezeDialer{})
	if err != nil {
		t.Fatal(err)
	}
	return a.name, c.listen(b, sessionSubs(a.name)...)
}

// state is what of the current state a new session got: its own attestation, the key list and
// the trust object.
type state struct{ attestation, keys, trust bool }

var (
	allThere  = state{true, true, true}
	noneThere = state{}
)

// sessionState says what of the current state msgs bring agent.
func sessionState(msgs []*nats.Msg, agent string) state {
	var got state
	for _, m := range msgs {
		switch m.Sub.Subject {
		case "deliver." + agent + ".presence":
			got.attestation = got.attestation || m.Subject == "presence.attest."+agent+".v1"
		case "deliver." + agent + ".keys":
			got.keys = got.keys || m.Subject == keysSubjectOfAnn
		case "deliver." + agent + ".trust":
			got.trust = got.trust || string(m.Data) == "r1"
		}
	}
	return got
}

// pausedCount is how many of agent's three consumers are paused.
func (c *cl) pausedCount(agent string) int {
	n := 0
	for _, bc := range boundConsumers {
		if until, _ := c.pausedIn(bc.stream, agent+bc.suffix); !until.IsZero() {
			n++
		}
	}
	return n
}

// A new session whose old process died with its connection still bound: the presence, key-list
// and trust consumers are made anew paused, and the attestation, the key list and the trust object
// all reach the new session after the pause. Red before #1401's bound check: all three went to the
// dead connection.
func TestANewSessionAfterADeadStillBoundConnectionGetsItsStateAfterThePause1401(t *testing.T) {
	c := boundLab(t)
	agent, bch := newSessionAfter(t, c, true)
	if n := c.pausedCount(agent); n != len(boundConsumers) {
		t.Errorf("%d of the %d consumers paused while the old connection is still bound", n, len(boundConsumers))
	}
	early := take(bch, lostPause/2)
	if got := sessionState(early, agent); got != noneThere {
		t.Fatalf("within the pause the new session has %+v, want none of it", got)
	}
	if got := sessionState(take(bch, lostPause+2*time.Second), agent); got != allThere {
		t.Fatalf("after the pause the new session has %+v, want all of it", got)
	}
}

// A new session whose old connection was closed, nothing bound: no consumer is paused, and the
// attestation, the key list and the trust object arrive at once, well within what a pause would be.
func TestANewSessionWithNothingBoundIsNotPaused1401(t *testing.T) {
	c := boundLab(t)
	agent, bch := newSessionAfter(t, c, false)
	if n := c.pausedCount(agent); n != 0 {
		t.Errorf("%d consumers paused although nothing was bound", n)
	}
	if got := sessionState(take(bch, lostPause/2), agent); got != allThere {
		t.Fatalf("at once the new session has %+v, want all of it", got)
	}
}

// A renewal whose old connection still counts alive (no "@presence", no lost): only the channel's, its
// people's and the direct messages' consumers wait. The presence consumer, which carries the
// attestation and the crown, the key lists and the trust objects never do.
func TestARenewalPausesOnlyTheLanesOfPostsWhileTheOldConnectionIsBound(t *testing.T) {
	c := boundLab(t)
	host, d := newHost(), &freezeDialer{}
	a, err := c.loginVia("ann", host, Hello{Home: "home", Since: map[string]uint64{consumers.SincePresence: 1}}, d)
	if err != nil {
		t.Fatal(err)
	}
	for n := range c.js.ConsumerNames("KEYS") {
		a.name = strings.TrimSuffix(n, "_keys")
	}
	take(c.listen(a, sessionSubs(a.name)...), 500*time.Millisecond)
	last := c.publish("bus.ch.home.agent-other", "p1")
	made := map[string]time.Time{}
	for _, bc := range boundConsumers {
		_, made[bc.suffix] = c.pausedIn(bc.stream, a.name+bc.suffix)
	}
	d.conn.frozen.Store(true)
	since := map[string]uint64{"home": last, consumers.SinceHu + "home": last, consumers.SinceDM: last}
	if _, err := c.loginVia("ann", host, Hello{Home: "home", Since: since}, &freezeDialer{}); err != nil {
		t.Fatal(err)
	}
	for _, lane := range []string{"_ch_home", "_hu_home", "_dm"} {
		if until, _ := c.pausedUntil(a.name + lane); until.IsZero() {
			t.Errorf("%s is not paused while the old connection is bound", lane)
		}
	}
	for _, bc := range boundConsumers {
		until, created := c.pausedIn(bc.stream, a.name+bc.suffix)
		if !until.IsZero() {
			t.Errorf("%s waits until %v at a renewal", bc.suffix, until)
		}
		if anew := !created.Equal(made[bc.suffix]); anew != (bc.suffix != "_presence") {
			t.Errorf("%s made anew: %v", bc.suffix, anew)
		}
	}
}

package callout

// A session's own attestation has a lead over the people's posts (RT-6.35 step 3a), since it says whom
// the session trusts. The consumers a login makes paused, after a lost connection and at a new session
// whose old connection is still bound (#1401), end their pauses that far apart. It is a time, no
// guarantee: here the replay is read well within it. The rig is bound_test.go's.

import (
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// crowdSize is how many other subjects the presence replay brings before the session's own attestation.
const crowdSize = 100

// personsWords are a person's posts that wait for a session: in its home, from the console and by direct message.
func personsWords(agent string) []string {
	return []string{"bus.hu.home.ann~k", "bus.ans.home.ann~k", "bus.hu.dm." + agent + ".ann~k"}
}

// awayAndBack logs in A, freezes it (its socket open and bound, reading nothing), has the presence
// stream and a person write meanwhile, logs in B with hello and subscribes as natsbus._open does. It
// returns the agent's name and B's subscription.
func awayAndBack(t *testing.T, c *cl, hello Hello) (string, chan *nats.Msg) {
	host, d := newHost(), &freezeDialer{}
	first := Hello{Home: "home", Since: map[string]uint64{consumers.SincePresence: 1}}
	a, err := c.loginVia("ann", host, first, d)
	if err != nil {
		t.Fatal(err)
	}
	for n := range c.js.ConsumerNames("KEYS") {
		a.name = strings.TrimSuffix(n, "_keys")
	}
	c.listen(a, sessionSubs(a.name)...)
	d.conn.frozen.Store(true)
	since := c.publish("bus.ch.home.agent-other", "before")
	for i := range crowdSize {
		c.publishIn("PRESENCE", fmt.Sprintf("presence.crown.home.agent-%d", i), "claim")
	}
	for _, subject := range personsWords(a.name) {
		c.publish(subject, "said")
	}
	hello.Home = "home"
	hello.Since = map[string]uint64{"home": since, consumers.SinceHu + "home": since, consumers.SinceDM: since}
	if !hello.Lost {
		hello.Since[consumers.SincePresence] = 1
	}
	b, err := c.loginVia("ann", host, hello, &freezeDialer{})
	if err != nil {
		t.Fatal(err)
	}
	return a.name, c.listen(b, sessionSubs(a.name)...)
}

// ownAttestationAt is where msgs bring agent's attestation; -1 when they do not.
func ownAttestationAt(msgs []*nats.Msg, agent string) int {
	return slices.IndexFunc(msgs, func(m *nats.Msg) bool { return m.Subject == "presence.attest."+agent+".v1" })
}

var pausedLogins = map[string]Hello{"after a loss": {Lost: true}, "a new session, the old one bound": {}}

func TestASessionsOwnAttestationHasALeadOverThePeoplesPosts(t *testing.T) {
	for name, hello := range pausedLogins {
		t.Run(name, func(t *testing.T) {
			agent, bch := awayAndBack(t, boundLab(t), hello)
			attestedFirst(t, take(bch, lostPause+time.Second), agent)
		})
	}
}

// attestedFirst fails for each of the person's words that msgs do not bring after agent's attestation.
func attestedFirst(t *testing.T, msgs []*nats.Msg, agent string) {
	t.Helper()
	at := ownAttestationAt(msgs, agent)
	if at < 0 {
		t.Fatalf("no attestation among %d messages", len(msgs))
	}
	for _, subject := range personsWords(agent) {
		said := slices.IndexFunc(msgs, func(m *nats.Msg) bool { return m.Subject == subject })
		if said < at { // -1: never came
			t.Errorf("%s came as message %d, the session's own attestation as %d", subject, said, at)
		}
	}
}

// orderLead is the least lead of the presence consumer: half a pause less the login's own time.
const orderLead = lostPause/2 - 500*time.Millisecond

// The lead does not hang on which consumer was made a moment earlier: the pauses end half a pause
// apart, less what the login itself takes, and nothing delivers before the whole pause is over (#1401).
func TestThePeoplesPauseEndsHalfAPauseAfterThePresenceOnes(t *testing.T) {
	for name, hello := range pausedLogins {
		t.Run(name, func(t *testing.T) {
			c := boundLab(t)
			agent, _ := awayAndBack(t, c, hello)
			peopleWaitLonger(t, c, agent)
			othersWaitAsBefore(t, c, agent)
		})
	}
}

func peopleWaitLonger(t *testing.T, c *cl, agent string) {
	t.Helper()
	attested, _ := c.pausedIn("PRESENCE", agent+"_presence")
	keys, _ := c.pausedIn("KEYS", agent+"_keys")
	for _, lane := range []string{"_hu_home", "_dm"} {
		until, created := c.pausedIn("BUS", agent+lane)
		if lead := until.Sub(attested); attested.IsZero() || lead < orderLead {
			t.Errorf("%s delivers %v after the presence consumer, want at least %v", lane, lead, orderLead)
		}
		if !until.After(keys) || until.Sub(created) < lostPause {
			t.Errorf("%s: made %v, paused until %v; the key lists until %v", lane, created, until, keys)
		}
	}
}

func othersWaitAsBefore(t *testing.T, c *cl, agent string) {
	t.Helper()
	attested, _ := c.pausedIn("PRESENCE", agent+"_presence")
	if own, _ := c.pausedIn("BUS", agent+"_ch_home"); own.Sub(attested) >= orderLead {
		t.Errorf("the channel's agents wait %v longer than the presence consumer", own.Sub(attested))
	}
	for _, bc := range boundConsumers {
		if until, created := c.pausedIn(bc.stream, agent+bc.suffix); until.Sub(created) < lostPause-100*time.Millisecond {
			t.Errorf("%s paused for %v only", bc.suffix, until.Sub(created))
		}
	}
}

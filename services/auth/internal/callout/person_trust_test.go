package callout

import (
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	natsjwt "github.com/nats-io/jwt/v2"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// A console login reads its own signed settings back (#1595, RT-6.52 step 10a): one consumer on
// TRUST, filtered to the login's own anchor, delivered on deliver.person.<login>.trust.

// trustOf is the login's trust consumer, nil without one.
func (c *cl) trustOf(person, login string) *nats.ConsumerInfo {
	return c.info(consumers.TrustStream, consumers.PersonTrustName(person, login))
}

// publishTrust stores one record on each subject.
func (c *cl) publishTrust(subjects ...string) {
	c.t.Helper()
	before := c.last(consumers.TrustStream)
	for _, s := range subjects {
		if err := c.nc.Publish(s, []byte(s)); err != nil {
			c.t.Fatal(err)
		}
	}
	waitFor(c.t, "the records in TRUST", func() bool { return c.last(consumers.TrustStream) == before+uint64(len(subjects)) })
}

func subjectsOf(msgs []*nats.Msg) (out []string) {
	for _, m := range msgs {
		if m.Header.Get("Status") == "" { // no idle heartbeat
			out = append(out, m.Subject)
		}
	}
	return out
}

// The filter comes from the identity the service itself holds: neither the connect name nor a claim
// that names another anchor widens it, for an operator and for a member's reader alike.
func TestALoginReadsItsOwnSignedSettingsWhateverTheRequestSays(t *testing.T) {
	own := []string{"trust.annown.ann~k", "trust.elsewhere.ann~k"}
	others := []string{"trust.annown.bob~k", "trust.annown.ann", "trust.annown.-", "trust.in.annown.ann~k"}
	widen := func(m jwt.MapClaims) {
		m["anchor"], m["owner_anchor"], m["home"] = "bob.k", "*", ">"
	}
	for name, l := range map[string]struct {
		tok  func(*cl) string
		kind string
	}{
		"an operator":       {func(c *cl) string { return c.consoleToken("ann", widen) }, "trust.*.*"},
		"a member's reader": {func(c *cl) string { return c.memberTok(widen) }, MemberReadKind},
	} {
		t.Run(name, func(t *testing.T) {
			c, _ := memberLab(t)
			c.publishTrust(slices.Concat(others, own)...)
			key := newHost()
			a, err := c.reader(l.tok(c), l.kind, key)
			if err != nil {
				t.Fatal(err)
			}
			ci := c.trustOf("person-ann~k", loginToken(key))
			if ci == nil || !slices.Equal(ci.Config.FilterSubjects, []string{"trust.*.ann~k"}) && ci.Config.FilterSubject != "trust.*.ann~k" {
				t.Fatalf("the trust consumer %+v", ci)
			}
			if got := subjectsOf(take(c.listen(a, consumers.PersonDeliver(loginToken(key), "trust")), time.Second)); !slices.Equal(got, own) {
				t.Fatalf("delivered %v, want %v", got, own)
			}
		})
	}
}

// No login reads another login's subject, of the same person or another one.
func TestNoLoginReadsAnothersSignedSettings(t *testing.T) {
	c, _ := memberLab(t)
	keyA, keyB := newHost(), newHost()
	if _, err := c.operator(c.consoleToken("ann", nil), keyA); err != nil {
		t.Fatal(err)
	}
	b, err := c.reader(c.memberTok(nil), MemberReadKind, keyB)
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{consumers.PersonDeliver(loginToken(keyA), "trust"), "deliver.person.*.trust", "trust.*.ann~k", "trust.>"} {
		if _, err := b.nc.SubscribeSync(s); err != nil {
			t.Fatal(err)
		}
		if !b.denied(t) {
			t.Errorf("a login may subscribe to %s", s)
		}
	}
}

// All seven deliver subjects of an operator fit into the credential's subscriptions.
func TestAnOperatorsSevenDeliverSubjectsFitTheSubscriptionLimit(t *testing.T) {
	c, fp := personLab(t)
	fp.see("home")
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	for _, what := range []string{"presence", "stats", "notices", "goals", "askcards", "prompts", "trust"} {
		if _, err := a.nc.SubscribeSync(consumers.PersonDeliver(loginToken(key), what)); err != nil {
			t.Fatal(err)
		}
	}
	if err := a.nc.Flush(); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-a.errs:
		t.Fatalf("a subscription was refused: %v", err)
	case <-time.After(300 * time.Millisecond):
	}
}

// Without the consumer the login goes on, and the one right that changes is the subject's: denied.
// With it nothing but that deny goes away: no JetStream API, no inbox, no publish subject.
func TestTheTrustConsumerChangesNoRightButItsOwnSubject(t *testing.T) {
	for name, tok := range map[string]func(*cl) string{
		"an operator":       func(c *cl) string { return c.consoleToken("ann", nil) },
		"a member's reader": func(c *cl) string { return c.memberTok(nil) },
	} {
		t.Run(name, func(t *testing.T) {
			c, _ := memberLab(t)
			key, now := newHost(), time.Now()
			claims := func() natsjwt.Permissions {
				return c.claimsOfKind(t, key, tok(c), MemberReadKind, now).Permissions
			}
			with := claims()
			if err := c.js.DeleteStream(consumers.TrustStream); err != nil {
				t.Fatal(err)
			}
			without := claims()
			subject := consumers.PersonDeliver(loginToken(key), "trust")
			if with.Sub.Deny.Contains(subject) || !without.Sub.Deny.Contains(subject) {
				t.Fatalf("subscribe denies with the consumer %v, without it %v", with.Sub.Deny, without.Sub.Deny)
			}
			without.Sub.Deny.Remove(subject)
			if !slices.Equal(with.Sub.Deny, without.Sub.Deny) || !slices.Equal(with.Sub.Allow, without.Sub.Allow) ||
				!slices.Equal(with.Pub.Allow, without.Pub.Allow) || !slices.Equal(with.Pub.Deny, without.Pub.Deny) {
				t.Fatalf("with the consumer %+v, without it %+v", with, without)
			}
			if !slices.Equal(with.Sub.Allow, natsjwt.StringList{"deliver.person." + loginToken(key) + ".>"}) {
				t.Fatalf("subscribe %v", with.Sub.Allow)
			}
			for _, s := range with.Pub.Allow {
				if strings.HasPrefix(s, "$") || strings.HasPrefix(s, "_INBOX") {
					t.Errorf("publish right %q", s)
				}
			}
		})
	}
}

func TestALoginWhoseTrustConsumerCannotBeMadeGoesOnAndIsDeniedTheSubject(t *testing.T) {
	c, fp := personLab(t)
	fp.see("home")
	if err := c.js.DeleteStream(consumers.TrustStream); err != nil {
		t.Fatal(err)
	}
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatalf("the login: %v", err)
	}
	if _, err := a.nc.SubscribeSync(consumers.PersonDeliver(loginToken(key), "trust")); err != nil {
		t.Fatal(err)
	}
	if !a.denied(t) {
		t.Fatal("the subject is readable without a consumer this login made or checked")
	}
}

func TestATrustConsumerThatIsSomeoneElsesRefusesTheLogin(t *testing.T) {
	c, fp := personLab(t)
	fp.see("home")
	key := newHost()
	if _, err := c.js.AddConsumer(consumers.TrustStream, &nats.ConsumerConfig{
		Durable: consumers.PersonTrustName("person-ann~k", loginToken(key)), DeliverSubject: "deliver.elsewhere",
		AckPolicy: nats.AckNonePolicy, Metadata: map[string]string{"person": "person-bob~k"}}); err != nil {
		t.Fatal(err)
	}
	if _, err := c.operator(c.consoleToken("ann", nil), key); err == nil {
		t.Fatal("a login connected over a trust consumer that is another person's")
	}
}

// The send-only credential reads nothing, so its login makes no consumer.
func TestASendOnlyLoginGetsNoTrustConsumer(t *testing.T) {
	c, _ := trustLab(t)
	key := newHost()
	a, err := c.operator(c.sendTok("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	for n := range c.js.ConsumerNames(consumers.TrustStream) {
		t.Errorf("a consumer on TRUST: %s", n)
	}
	if _, err := a.nc.SubscribeSync(consumers.PersonDeliver(loginToken(key), "trust")); err != nil {
		t.Fatal(err)
	}
	if !a.denied(t) {
		t.Fatal("a send-only login may read signed settings")
	}
}

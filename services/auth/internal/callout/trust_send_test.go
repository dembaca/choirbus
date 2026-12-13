package callout

// The send-only credential (ADR-024 amendment of 2026-12-13, decided by dembaca, ask
// n1:ai-agent-bus-dev:17824): a member of the bus who is no operator gets a credential that
// publishes the person's own trust subjects and nothing else, and subscribes to nothing. Through
// the real server.

import (
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

// sendTok is a console token of a member who is no operator.
func (c *cl) sendTok(owner string, edit func(jwt.MapClaims)) string {
	return c.consoleToken(owner, func(m jwt.MapClaims) {
		m["groups"] = []string{testrealm.MemberGroup}
		if edit != nil {
			edit(m)
		}
	})
}

func TestANonOperatorMemberGetsACredentialThatPublishesOnlyTheirOwnTrustSubjects(t *testing.T) {
	c, _ := trustLab(t)
	key := newHost()
	tok := c.sendTok("ann", nil)
	a, err := c.operator(tok, key)
	if err != nil {
		t.Fatalf("a member without the operators' group was refused: %v", err)
	}
	for _, s := range []string{"trust.annhome.ann~k", "trust.in.memberhome.ann~k"} {
		if !c.publishedTrust(t, a, s) {
			t.Errorf("publish %s was refused", s)
		}
	}
	for _, s := range []string{
		"trust.annhome.bob~k", "trust.in.memberhome.bob~k", // another's anchor
		"trust.bobhome.ann~k", "trust.in.bobhome.ann~k", "trust.memberhome.ann~k", // another's home, a member's owner subject
		"trust.>", "trust.annhome.*", // a wildcard
		"bus.ans.annhome.ann~k", "bus.remark.annhome.ann~k", // the operators' answer and remark
		"notice.confirm.ann~k.x",                                     // the login's confirmation
		"$JS.API.STREAM.INFO.TRUST", "$JS.API.CONSUMER.CREATE.TRUST", // no JetStream API
		"_INBOX.x", "bus.ch.annhome.ann~k", "presence.ann~k.x", // nothing else
	} {
		if c.publishedTrust(t, a, s) {
			t.Errorf("publish %s allowed", s)
		}
	}
	for _, s := range []string{"trust.>", "trust.annhome.ann~k", "_INBOX.>", "$JS.API.>", "bus.>", "deliver.>", ">"} {
		if _, err := a.nc.Subscribe(s, func(*nats.Msg) {}); err == nil && !a.denied(t) {
			t.Errorf("subscribing to %s was allowed", s)
		}
	}
}

func TestTheSendOnlyCredentialHoldsExactlyTheTrustSubjectsAndLastsNoLongerThanTheWindow(t *testing.T) {
	c, _ := trustLab(t)
	key := newHost()
	tok := c.sendTok("ann", nil)
	now := time.Now()
	uc := c.personClaimsAt(t, key, tok, now)
	want := map[string]bool{"trust.annhome.ann~k": true, "trust.in.memberhome.ann~k": true}
	if len(uc.Permissions.Pub.Allow) != len(want) {
		t.Fatalf("publish %v", uc.Permissions.Pub.Allow)
	}
	for _, s := range uc.Permissions.Pub.Allow {
		if !want[s] {
			t.Errorf("publish right %q", s)
		}
	}
	if len(uc.Permissions.Pub.Deny) != 0 || len(uc.Permissions.Sub.Allow) != 0 ||
		len(uc.Permissions.Sub.Deny) != 1 || uc.Permissions.Sub.Deny[0] != ">" {
		t.Errorf("deny %v, subscribe allow %v, subscribe deny %v", uc.Permissions.Pub.Deny, uc.Permissions.Sub.Allow, uc.Permissions.Sub.Deny)
	}
	if !uc.Tags.Contains("person-send") || uc.Tags.Contains("person") {
		t.Errorf("tags %v", uc.Tags)
	}
	if uc.Limits.Payload != MaxPersonPayload {
		t.Errorf("payload %d", uc.Limits.Payload)
	}
	if end := now.Add(AnswerLoginWindow).Unix(); uc.Expires > end || uc.Expires <= now.Unix() {
		t.Errorf("expires %d, window ends %d", uc.Expires, end)
	}
}

func TestWhoHasNoTrustRightOrIsNoMemberOrComesFromAStaleLoginStaysRefusedAsBefore(t *testing.T) {
	c, dir := trustLab(t)
	if _, err := dir.Login(ctx5(t), "sub-carol", "carol.k", "carol.k"); err != nil {
		t.Fatal(err)
	}
	stale := time.Now().Add(-AnswerLoginWindow - time.Minute).Unix()
	for name, tok := range map[string]string{
		"a member with no home":       c.sendTok("carol", nil),
		"not a member of the bus":     c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = []string{} }),
		"a login past its window":     c.sendTok("ann", func(m jwt.MapClaims) { m["auth_time"] = stale }),
		"a token without auth_time":   c.sendTok("ann", func(m jwt.MapClaims) { delete(m, "auth_time") }),
		"another group, not a member": c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = []string{"somewhere"} }),
	} {
		seen := len(c.logs.String())
		if _, err := c.operator(tok, newHost()); err == nil {
			t.Errorf("%s: connected", name)
		}
		if !strings.Contains(c.logs.String()[seen:], ErrNotOperator.Error()) {
			t.Errorf("%s: the log does not say %q", name, ErrNotOperator.Error())
		}
	}
}

func TestAnOperatorsCredentialIsUnchangedByTheSendOnlyPath(t *testing.T) {
	c, _ := trustLab(t)
	key := newHost()
	uc := c.personClaimsAt(t, key, c.consoleToken("ann", nil), time.Now())
	if !uc.Tags.Contains("person") || uc.Tags.Contains("person-send") || len(uc.Permissions.Sub.Allow) == 0 {
		t.Errorf("tags %v, subscribe %v", uc.Tags, uc.Permissions.Sub.Allow)
	}
}

func TestTheSendOnlyLimitIsPerPerson(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	s := newSenders(Limit{})
	for i := range DefaultSendBurst {
		if !s.admit("sub-a", now) {
			t.Fatalf("send %d refused inside the burst", i+1)
		}
	}
	if s.admit("sub-a", now) {
		t.Error("a send over the burst was taken")
	}
	if !s.admit("sub-b", now) {
		t.Error("another person was held back by a's sends")
	}
	if !s.admit("sub-a", now.Add(10*time.Second)) { // 12 a minute: one token every 5 s
		t.Error("the bucket did not refill")
	}
	if !newSenders(Limit{Off: true}).admit("sub-a", now) {
		t.Error("the limit is off and still refused")
	}
}

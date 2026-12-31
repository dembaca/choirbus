package callout

// The send-only credential (ADR-024 amendment of 2026-12-13, decided by dembaca, ask
// n1:ai-agent-bus-dev:17824): a member of the bus who is no operator gets a credential that
// publishes the person's own trust subjects and nothing else, and subscribes to nothing. Since
// 0.123.0 those are the subjects of the person's own key alone, <trust>.<home>.<own anchor> in the
// homes of their own agents and, from 0.134.0, in the open homes they own or belong to: it is how
// a person outside the operators' group sends their own signed records (RT-6.52). Through the real
// server.

import (
	"encoding/base64"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	natsjwt "github.com/nats-io/jwt/v2"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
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
	// her agent's home, and from 0.134.0 the homes she is a member of with no agent there
	for _, s := range []string{"trust.annhome.ann~k", "trust.memberhome.ann~k", "trust.pubmember.ann~k"} {
		if !c.publishedTrust(t, a, s) {
			t.Errorf("publish %s was refused", s)
		}
	}
	for _, s := range []string{
		"trust.in.memberhome.ann~k", "trust.in.annhome.ann~k", "trust.in.>", // no member's subject any more
		"trust.annhome.bob~k", "trust.in.memberhome.bob~k", "trust.memberhome.bob~k", // another's anchor
		"trust.bobhome.ann~k", "trust.in.bobhome.ann~k", "trust.halted.ann~k", "trust.open.ann~k", // another's home, a halted one, a public one
		"trust.>", "trust.annhome.*", // a wildcard
		"bus.ans.annhome.ann~k", "bus.note.annhome.ann~k", // the operators' answer and remark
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
	want := map[string]bool{"trust.annhome.ann~k": true, "trust.memberhome.ann~k": true, "trust.pubmember.ann~k": true}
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
	if end := now.Add(SendCredentialLife).Unix(); uc.Expires > end || uc.Expires <= now.Unix() {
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

func TestTheSendOnlyLimitIsPerPersonAndLogsOncePerMinute(t *testing.T) {
	now := time.Unix(1_800_000_000, 0)
	s := newSenders(Limit{})
	for i := range DefaultSendBurst {
		if ok, _ := s.admit("sub-a", now); !ok {
			t.Fatalf("credential %d refused inside the burst", i+1)
		}
	}
	ok, logIt := s.admit("sub-a", now)
	if ok || !logIt {
		t.Errorf("over the burst: ok %v, log %v", ok, logIt)
	}
	if ok, logIt := s.admit("sub-a", now.Add(time.Second)); ok || logIt {
		t.Errorf("a second refusal inside a minute: ok %v, log %v", ok, logIt)
	}
	if ok, _ := s.admit("sub-b", now); !ok {
		t.Error("another person was held back by a's credentials")
	}
	if ok, _ := s.admit("sub-a", now.Add(10*time.Second)); !ok { // 12 a minute: one token every 5 s
		t.Error("the bucket did not refill")
	}
	if ok, _ := newSenders(Limit{Off: true}).admit("sub-a", now); !ok {
		t.Error("the limit is off and still refused")
	}
}

func TestAPersonOverTheirSendLimitIsRefusedWithoutChargingTheSourceOrTheDirectory(t *testing.T) {
	c, _ := trustLab(t)
	c.svc.limit = limited(Limit{Rate: 1, Burst: 30})
	c.svc.senders = newSenders(Limit{})
	key := newHost()
	tok := c.sendTok("ann", nil)
	now := time.Now()
	host := "198.51.100.9"
	one := func() error {
		srv, _ := nkeys.CreateServer()
		pub, _ := key.PublicKey()
		sig, _ := key.Sign([]byte("nonce-send"))
		req, err := c.svc.request(serverRequest(t, srv, func(q *natsjwt.AuthorizationRequestClaims) {
			q.ClientInformation.Nonce, q.ClientInformation.Host = "nonce-send", host
			q.ConnectOptions.Nkey, q.ConnectOptions.Token = pub, tok
			q.ConnectOptions.SignedNonce = base64.RawURLEncoding.EncodeToString(sig)
		}), now)
		if err != nil {
			t.Fatal(err)
		}
		_, _, err = c.svc.answer(ctx5(t), req, now)
		return err
	}
	for i := range DefaultSendBurst {
		if err := one(); err != nil {
			t.Fatalf("credential %d: %v", i+1, err)
		}
	}
	if err := one(); !errors.Is(err, ErrTooManySends) {
		t.Fatalf("over the limit: %v", err)
	}
	if !ownFault(ErrTooManySends) {
		t.Error("the person's own limit is charged to the source")
	}
	// the source's bucket paid for the seven requests only (one token each): no failure weight on top
	if n := admits(c.svc.limit, host, now); n < 20 {
		t.Errorf("the source has %d tokens left of 30 after 7 requests: the refusal was charged to it", n)
	}
}

func TestABrakedMemberIsRefusedOnTheSendOnlyPathToo(t *testing.T) {
	c, _ := trustLab(t)
	setBrake(t, c.brake, "sub:sub-ann\n")
	seen := len(c.logs.String())
	if _, err := c.operator(c.sendTok("ann", nil), newHost()); err == nil {
		t.Fatal("a braked member got a credential")
	}
	if !strings.Contains(c.logs.String()[seen:], ErrStopped.Error()) {
		t.Errorf("the log does not name the brake: %s", c.logs.String()[seen:])
	}
}

// A refusal after the token verified is no credential guess: it weighs on the person's bucket, not on the
// source (the console gateway's one address), or one member without a right locks every operator's connect
// out (the security review of #985/#987).
func TestAVerifiedLoginWithNoSendRightIsNotChargedToTheSource(t *testing.T) {
	c, dir := trustLab(t)
	if _, err := dir.Login(ctx5(t), "sub-carol", "carol.k", "carol.k"); err != nil {
		t.Fatal(err)
	}
	c.svc.limit = limited(Limit{Rate: 1, Burst: 30})
	c.svc.senders = newSenders(Limit{})
	host := "198.51.100.10"
	now := time.Now()
	answer := func(tok string) error {
		key := newHost()
		srv, _ := nkeys.CreateServer()
		pub, _ := key.PublicKey()
		sig, _ := key.Sign([]byte("nonce-x"))
		req, err := c.svc.request(serverRequest(t, srv, func(q *natsjwt.AuthorizationRequestClaims) {
			q.ClientInformation.Nonce, q.ClientInformation.Host = "nonce-x", host
			q.ConnectOptions.Nkey, q.ConnectOptions.Token = pub, tok
			q.ConnectOptions.SignedNonce = base64.RawURLEncoding.EncodeToString(sig)
		}), now)
		if err != nil {
			t.Fatal(err)
		}
		_, _, err = c.svc.answer(ctx5(t), req, now)
		return err
	}
	norights := c.sendTok("carol", nil) // a member with no home
	for i := range 20 {
		err := answer(norights)
		if !errors.Is(err, ErrNotOperator) && !errors.Is(err, ErrTooManySends) {
			t.Fatalf("refusal %d: %v", i+1, err)
		}
	}
	if !ownFault(errNoSendRight) {
		t.Error("a verified login's refusal is charged to the source")
	}
	// 20 requests cost the source one token each and no failure weight (10 each would be 200 > the burst)
	if n := admits(c.svc.limit, host, now); n < 5 {
		t.Errorf("the source has %d tokens left of 30 after 20 refused sends: they were charged to it", n)
	}
}

// The same for every refusal after the verified token and the person's bucket: a braked member (the brake is
// read by enrolPerson, after the right) must not weigh on the console gateway's address either (the re-check
// of #985/#987: sends 12 a minute at ten tokens a refusal would out-run the source's refill).
func TestABrakedMembersRefusedSendsAreNotChargedToTheSource(t *testing.T) {
	c, _ := trustLab(t)
	setBrake(t, c.brake, "sub:sub-ann\n")
	c.svc.limit = limited(Limit{Rate: 1, Burst: 30})
	c.svc.senders = newSenders(Limit{})
	host, now, tok := "198.51.100.11", time.Now(), c.sendTok("ann", nil)
	for i := range DefaultSendBurst {
		key := newHost()
		srv, _ := nkeys.CreateServer()
		pub, _ := key.PublicKey()
		sig, _ := key.Sign([]byte("nonce-b"))
		req, err := c.svc.request(serverRequest(t, srv, func(q *natsjwt.AuthorizationRequestClaims) {
			q.ClientInformation.Nonce, q.ClientInformation.Host = "nonce-b", host
			q.ConnectOptions.Nkey, q.ConnectOptions.Token = pub, tok
			q.ConnectOptions.SignedNonce = base64.RawURLEncoding.EncodeToString(sig)
		}), now)
		if err != nil {
			t.Fatal(err)
		}
		if _, _, err = c.svc.answer(ctx5(t), req, now); !errors.Is(err, ErrStopped) {
			t.Fatalf("refusal %d: %v", i+1, err)
		}
	}
	if !ownFault(chargedToPerson{ErrStopped}) || !errors.Is(chargedToPerson{ErrStopped}, ErrStopped) {
		t.Error("a refusal after the person's bucket is charged to the source, or hides its own error")
	}
	if n := admits(c.svc.limit, host, now); n < 20 {
		t.Errorf("the source has %d tokens left of 30 after %d braked sends: they were charged to it", n, DefaultSendBurst)
	}
}

// RT-6.52 step 10a from 0.134.0: a member of the bus with no agent anywhere, who is a member of
// one open home, has a home to send to, so the send-only login is theirs: exactly that subject.
// Removed from the home, the next login is refused as before.
func TestAMemberOfAHomeWithNoAgentGetsTheSendOnlyCredentialForIt(t *testing.T) {
	c, dir := trustLab(t)
	if _, err := dir.Login(ctx5(t), "sub-carol", "carol.k", "carol.k"); err != nil {
		t.Fatal(err)
	}
	if _, err := c.operator(c.sendTok("carol", nil), newHost()); err == nil {
		t.Fatal("a member of no home connected")
	}
	rev, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "carolmember", Owner: "sub-x", Members: []string{"sub-x", "sub-carol"}}, 0)
	if err != nil {
		t.Fatal(err)
	}
	key := newHost()
	tok := c.sendTok("carol", nil)
	a, err := c.operator(tok, key)
	if err != nil {
		t.Fatalf("a member of an open home was refused: %v", err)
	}
	if !c.publishedTrust(t, a, "trust.carolmember.carol~k") {
		t.Error("publish in her member home was refused")
	}
	for _, s := range []string{"trust.carolmember.ann~k", "trust.annhome.carol~k", "trust.memberhome.carol~k", "trust.carolmember.*"} {
		if c.publishedTrust(t, a, s) {
			t.Errorf("publish %s allowed", s)
		}
	}
	uc := c.personClaimsAt(t, key, tok, time.Now())
	if got := uc.Permissions.Pub.Allow; len(got) != 1 || got[0] != "trust.carolmember.carol~k" || !uc.Tags.Contains("person-send") {
		t.Errorf("publish %v, tags %v", got, uc.Tags)
	}
	if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "carolmember", Owner: "sub-x", Members: []string{"sub-x"}}, rev); err != nil {
		t.Fatal(err)
	}
	if _, err := c.operator(c.sendTok("carol", nil), newHost()); err == nil {
		t.Error("removed from her only home, she still got a send-only credential")
	}
}

// ownHomes puts an agent of ann's into n more homes and names them after annhome.
func ownHomes(t *testing.T, dir *directory.Store, n int) []string {
	t.Helper()
	homes := []string{"annhome"}
	for i := range n {
		home := fmt.Sprintf("annhome%d", i)
		homes = append(homes, home)
		if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-" + home, Owner: "ann.k",
			Channels: []string{home}, Home: home, Exp: time.Now().Add(Lifetime).Unix()}); err != nil {
			t.Fatal(err)
		}
	}
	return homes
}

// #1603: one signature's homes, more than DefaultSendBurst of them, go over one credential: the
// console's server keeps the connection, so the person's bucket is taken once.
func TestOneSendOnlyCredentialPublishesEveryOwnHomeOfASignature(t *testing.T) {
	c, dir := trustLab(t)
	homes := ownHomes(t, dir, DefaultSendBurst+2)
	a, err := c.operator(c.sendTok("ann", nil), newHost())
	if err != nil {
		t.Fatal(err)
	}
	for _, home := range homes {
		if !c.publishedTrust(t, a, "trust."+home+".ann~k") {
			t.Errorf("publish for %s was refused", home)
		}
	}
}

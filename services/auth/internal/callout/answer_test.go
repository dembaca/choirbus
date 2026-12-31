package callout

// Answering asks from the operator console (issue 285, the owner's go of
// 2026-11-29, ask n1:ai-agent-bus-dev:2341; RT-6.42 step 14, RT-6.43): a
// person's credential publishes <bus>.ans.<home>.<own anchor>, only in the
// homes where an agent that is the person's or trusts the person directly
// asks, by the trust index the login service writes, through the real
// server.

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	natsjwt "github.com/nats-io/jwt/v2"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/notices"
)

// answerLab is personLab with the real directory behind the console's path:
// ann (anchor ann.k) is bound; the channel "open" is public; bob's agent
// (home bobhome, guest guestx) trusts ann; cat's agent (home cathome) trusts
// nobody.
func answerLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, _ := personLab(t)
	dnc, err := nats.Connect(c.url, nats.UserInfo("admin", "pwd"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(dnc.Close)
	js, err := jetstream.New(dnc)
	if err != nil {
		t.Fatal(err)
	}
	dir, err := directory.Open(ctx5(t), js, "", false)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := dir.Login(ctx5(t), "sub-ann", "ann.k", "ann.k"); err != nil {
		t.Fatal(err)
	}
	if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "open", Owner: "sub-x", Public: true}, 0); err != nil {
		t.Fatal(err)
	}
	exp := time.Now().Add(Lifetime).Unix()
	for _, r := range []directory.AgentTrust{
		{Agent: "agent-bob1", Owner: "bob.k", Trusted: []string{"ann.k"}, Channels: []string{"bobhome", "guestx"}, Home: "bobhome", Exp: exp},
		{Agent: "agent-cat1", Owner: "cat.k", Channels: []string{"cathome"}, Home: "cathome", Exp: exp},
	} {
		if err := dir.PutAgentTrust(ctx5(t), r); err != nil {
			t.Fatal(err)
		}
	}
	c.svc.SetPersons(c.svc.personHooks().verifier, directory.Persons{Store: dir, Log: slogTo(c.logs)})
	return c, dir
}

// published says whether the person's publish on subject was taken: no
// permissions violation, and the BUS stream holds it.
func (c *cl) published(t *testing.T, a *agent, subject string, body []byte) bool {
	t.Helper()
	before := c.last("BUS")
	if err := a.nc.Publish(subject, body); err != nil {
		t.Fatal(err)
	}
	if a.denied(t) {
		return false
	}
	m, err := c.js.GetLastMsg("BUS", subject)
	if err != nil || m.Sequence <= before || string(m.Data) != string(body) {
		t.Fatalf("%s: not denied, but not in BUS either (%v)", subject, err)
	}
	return true
}

func answerBody(pad int) []byte {
	b := `{"v":1,"kind":"answer","ask":7,"choice":"go","card":"` + strings.Repeat("a", 64) + `","name":"Ann"}`
	return []byte(b + strings.Repeat(" ", pad))
}

func TestAPersonAnswersOnlyUnderTheirOwnAnchorInATrustingHome(t *testing.T) {
	c, _ := answerLab(t)
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	if !c.published(t, a, "bus.ans.bobhome.ann~k", answerBody(0)) {
		t.Fatal("the answer in the trusting agent's home was refused")
	}
	for _, s := range []string{
		"bus.ans.bobhome.bob~k",    // another anchor
		"bus.ans.bobhome.ann",      // a prefix of the own anchor
		"bus.ans.cathome.ann~k",    // a home whose agent does not trust ann
		"bus.ans.open.ann~k",       // a public channel nobody's agent asks ann in
		"bus.ans.guestx.ann~k",     // a guest channel of the trusting agent, not its home
		"bus.ans.lobby.ann~k",      // no record names it
		"bus.ans.bobhome.ann~k.x",  // a token more
		"bus.hu.bobhome.ann~k",     // the bridge's people subject
		"bus.ch.bobhome.ann~k",     // an agent's post subject
		"bus.remark.bobhome.ann~k", // nobody has a right there (ADR-031)
		"bus.hu.dm.agent-bob1.ann~k",
	} {
		if c.published(t, a, s, answerBody(0)) {
			t.Errorf("publish %s allowed", s)
		}
	}
	// The credential itself: the confirmation, the one answer subject and the one
	// remark subject (#770), the chat link request (#796), exact, no wildcard; the payload limit a remark needs.
	uc := c.personClaims(t, key)
	login := loginToken(key)
	if !slices.Equal(uc.Permissions.Pub.Allow, natsjwt.StringList{"notice.confirm.ann~k." + login, "bus.ans.bobhome.ann~k",
		"bus.note.bobhome.ann~k", "req.chatlinks.ann~k." + login}) ||
		len(uc.Permissions.Pub.Deny) != 0 || uc.Limits.Payload != MaxPersonPayload || MaxAnswer != 1024 || MaxPersonPayload != 8192 {
		t.Fatalf("permissions %+v, payload %d", uc.Permissions.Pub, uc.Limits.Payload)
	}
}

// The payload limit (RISK-14): a body of exactly MaxPersonPayload bytes (a remark's
// bound, #770; an answer's decoders hold MaxAnswer themselves) is taken; one byte more
// is refused by the client, and written past the client it closes the login before
// anyone reads it.
func TestAnAnswerOverTheLimitClosesTheLogin(t *testing.T) {
	c, _ := answerLab(t)
	key := newHost()
	pub, _ := key.PublicKey()
	d := &rawDialer{}
	nc, err := nats.Connect(c.url, nats.Nkey(pub, key.Sign), nats.Token(c.consoleToken("ann", nil)),
		nats.SetCustomDialer(d), nats.MaxReconnects(0))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	a := &agent{name: "person-ann~k", nc: nc, errs: make(chan error, 16)}
	waitFor(t, "the server's payload limit told to the login", func() bool { return nc.MaxPayload() == MaxPersonPayload })
	const subject = "bus.note.bobhome.ann~k"
	full := answerBody(MaxPersonPayload - len(answerBody(0)))
	if len(full) != MaxPersonPayload || !c.published(t, a, subject, full) {
		t.Fatalf("a body of %d bytes was refused", len(full))
	}
	before := c.last("BUS")
	over := append(full, ' ')
	if err := nc.Publish(subject, over); !errors.Is(err, nats.ErrMaxPayload) {
		t.Fatalf("the client sent %d bytes: %v", len(over), err)
	}
	if _, err := d.conn.Write([]byte("PUB " + subject + " " + strconv.Itoa(len(over)) + "\r\n" + string(over) + "\r\n")); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the login closed for its payload", nc.IsClosed)
	if err := nc.LastError(); err == nil || !strings.Contains(strings.ToLower(err.Error()), "maximum payload") {
		t.Fatalf("closed with %v", err)
	}
	time.Sleep(200 * time.Millisecond)
	if after := c.last("BUS"); after != before {
		t.Fatalf("BUS took %d messages after the refused one", after-before)
	}
}

// The right follows the trust index at every renewal: a trust the agent's
// host dropped, a record that expired, and a newly trusting agent show in
// the person's next credential.
func TestTheAnswerRightFollowsTheTrustIndexAtRenewal(t *testing.T) {
	c, dir := answerLab(t)
	key := newHost()
	login := func() *agent {
		t.Helper()
		a, err := c.operator(c.consoleToken("ann", nil), key)
		if err != nil {
			t.Fatal(err)
		}
		return a
	}
	a := login()
	if !c.published(t, a, "bus.ans.bobhome.ann~k", answerBody(0)) || c.published(t, a, "bus.ans.cathome.ann~k", answerBody(0)) {
		t.Fatal("before the change")
	}
	exp := time.Now().Add(Lifetime).Unix()
	// bob's host drops ann; cat's agent now trusts her
	for _, r := range []directory.AgentTrust{
		{Agent: "agent-bob1", Owner: "bob.k", Channels: []string{"bobhome", "guestx"}, Home: "bobhome", Exp: exp},
		{Agent: "agent-cat1", Owner: "cat.k", Trusted: []string{"ann.k"}, Channels: []string{"cathome"}, Home: "cathome", Exp: exp},
	} {
		if err := dir.PutAgentTrust(ctx5(t), r); err != nil {
			t.Fatal(err)
		}
	}
	// the next credential (a renewal) has the changed rights
	a = login()
	if c.published(t, a, "bus.ans.bobhome.ann~k", answerBody(0)) || !c.published(t, a, "bus.ans.cathome.ann~k", answerBody(0)) {
		t.Fatal("after the renewal")
	}
	// cat's record expired a day ago, past the answer grace (#1547): nothing left
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-cat1", Owner: "cat.k", Trusted: []string{"ann.k"},
		Channels: []string{"cathome"}, Home: "cathome", Exp: time.Now().Add(-directory.AnswerGrace - time.Second).Unix()}); err != nil {
		t.Fatal(err)
	}
	a = login()
	if c.published(t, a, "bus.ans.cathome.ann~k", answerBody(0)) {
		t.Fatal("a record a day past its expiry still opens its home")
	}
	if uc := c.personClaims(t, key); !slices.Equal(uc.Permissions.Pub.Allow, natsjwt.StringList{notices.ConfirmSubject("ann~k", loginToken(key)),
		"req.chatlinks.ann~k." + loginToken(key)}) {
		t.Fatalf("permissions %+v", uc.Permissions.Pub)
	}
	// The person's own agent's home opens too (owner, not only trusted).
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-ann1", Owner: "ann.k", Channels: []string{"annhome"},
		Home: "annhome", Exp: exp}); err != nil {
		t.Fatal(err)
	}
	a = login()
	if !c.published(t, a, "bus.ans.annhome.ann~k", answerBody(0)) {
		t.Fatal("the own agent's home refused")
	}
}

// End to end: ann's answer from her console credential reaches the people
// deliver subject of the trusting agent's home, under its own subject.
func TestAConsoleAnswerReachesTheTrustingAgentsPeopleConsumer(t *testing.T) {
	c, dir := answerLab(t)
	c.setup() // bob is a member of home
	bob, err := c.login("bob", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: bob.name, Owner: "bob", Trusted: []string{"ann.k"},
		Channels: []string{"home"}, Home: "home", Exp: time.Now().Add(Lifetime).Unix()}); err != nil {
		t.Fatal(err)
	}
	in := c.listen(bob, "deliver."+bob.name+".hu.home")
	a, err := c.operator(c.consoleToken("ann", nil), newHost())
	if err != nil {
		t.Fatal(err)
	}
	if !c.published(t, a, "bus.ans.home.ann~k", answerBody(0)) {
		t.Fatal("the answer was refused")
	}
	got := take(in, time.Second)
	if len(got) != 1 || got[0].Subject != "bus.ans.home.ann~k" || string(got[0].Data) != string(answerBody(0)) {
		t.Fatalf("delivered %v", got)
	}
}

// personClaims issues a credential for ann's login key as the server's
// callout request asks for it, and returns its claims.
func (c *cl) personClaims(t *testing.T, key nkeys.KeyPair) *natsjwt.UserClaims {
	t.Helper()
	return c.personClaimsAt(t, key, c.consoleToken("ann", nil), time.Now())
}

// personClaimsAt is the user JWT the service issues for the console token tok
// at the check time now.
func (c *cl) personClaimsAt(t *testing.T, key nkeys.KeyPair, tok string, now time.Time) *natsjwt.UserClaims {
	t.Helper()
	return c.claimsOfKind(t, key, tok, "", now)
}

// claimsOfKind is personClaimsAt with a connect name, the kind a member's reader asks for.
func (c *cl) claimsOfKind(t *testing.T, key nkeys.KeyPair, tok, kind string, now time.Time) *natsjwt.UserClaims {
	t.Helper()
	uc, err := natsjwt.DecodeUserClaims(c.userJWTOfKind(t, key, tok, kind, now))
	if err != nil {
		t.Fatal(err)
	}
	return uc
}

// userJWT is the user JWT the service issues for the console token tok now, as encoded.
func (c *cl) userJWT(t *testing.T, key nkeys.KeyPair, tok string) string {
	t.Helper()
	return c.userJWTOfKind(t, key, tok, "", time.Now())
}

// userJWTOfKind is the encoded user JWT of claimsOfKind.
func (c *cl) userJWTOfKind(t *testing.T, key nkeys.KeyPair, tok, kind string, now time.Time) string {
	t.Helper()
	srv, _ := nkeys.CreateServer()
	pub, _ := key.PublicKey()
	nonce := "nonce-answer"
	sig, _ := key.Sign([]byte(nonce))
	req, err := c.svc.request(serverRequest(t, srv, func(q *natsjwt.AuthorizationRequestClaims) {
		q.ClientInformation.Nonce = nonce
		q.ConnectOptions.Nkey = pub
		q.ConnectOptions.SignedNonce = base64.RawURLEncoding.EncodeToString(sig)
		q.ConnectOptions.Token = tok
		q.ConnectOptions.Name = kind
	}), now)
	if err != nil {
		t.Fatal(err)
	}
	userJWT, _, err := c.svc.authorize(ctx5(t), req, now)
	if err != nil {
		t.Fatal(err)
	}
	return userJWT
}

// Through real agent logins and the trust index the login service writes
// itself: ann's right is on the trusting agent's home alone, never on its
// guest channel, and never on the lobby, which no record holds, also when
// a hello names it as its home.
func TestARealAgentLoginGivesTheRightOnItsHomeOnly(t *testing.T) {
	c, dir := answerLab(t)
	c.setup()                                                        // bob is a member of home and secret
	c.chat.Channels["bob"] = append(c.chat.Channels["bob"], "lobby") // and of the lobby, so it is granted
	c.svc.SetTrust(trustMap{"ann": "ann.k"})
	ix := &directory.TrustIndex{Store: dir, Log: slogTo(c.logs)}
	c.svc.SetTrustIndex(ix)
	if _, err := c.login("bob", newHost(), Hello{Home: "home", Guests: []string{"secret"}, Lobby: true, Trusted: []string{"ann"}}); err != nil {
		t.Fatal(err)
	}
	lobbyAgent, err := c.login("bob", newHost(), Hello{Home: "lobby", Lobby: true, Trusted: []string{"ann"}})
	if err != nil {
		t.Fatal(err)
	}
	homes, err := (directory.Persons{Store: dir}).Answerable(ctx5(t), "sub-ann")
	if err != nil || !slices.Equal(homes, []string{"bobhome", "home"}) {
		t.Fatalf("ann answers in %v (%v); the lobby agent %s", homes, err, lobbyAgent.name)
	}
	a, err := c.operator(c.consoleToken("ann", nil), newHost())
	if err != nil {
		t.Fatal(err)
	}
	if !c.published(t, a, "bus.ans.home.ann~k", answerBody(0)) {
		t.Fatal("the trusting agent's home refused")
	}
	for _, s := range []string{"bus.ans.secret.ann~k", "bus.ans.lobby.ann~k"} {
		if c.published(t, a, s, answerBody(0)) {
			t.Errorf("publish %s allowed", s)
		}
	}
}

// A connection keeps the rights of the credential it was given: after bob's
// host drops ann, her open connection may still answer in bobhome until its
// credential ends (NATS closes it at the JWT's exp: Lifetime after its issue,
// since 0.127.0 no fresh-login window, #1167, which
// TestTheAnswerRightNeedsNoFreshLogin pins), while her next credential has no
// such right. The expiry itself is not waited for here.
func TestAnOpenConnectionKeepsItsRightUntilItsCredentialEnds(t *testing.T) {
	c, dir := answerLab(t)
	key := newHost()
	old, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	if r := c.ownRecord(t, key); r.AnswerUntil != r.Exp || r.Exp-r.IAT > int64(Lifetime.Seconds()) {
		t.Fatalf("the first credential's record %+v: not bounded by the credential's life", r)
	}
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-bob1", Owner: "bob.k",
		Channels: []string{"bobhome"}, Home: "bobhome", Exp: time.Now().Add(Lifetime).Unix()}); err != nil {
		t.Fatal(err)
	}
	renewed, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	if c.published(t, renewed, "bus.ans.bobhome.ann~k", answerBody(0)) {
		t.Fatal("the renewed credential still answers in bobhome")
	}
	if !c.published(t, old, "bus.ans.bobhome.ann~k", answerBody(0)) {
		t.Fatal("the open connection lost its right before its credential ended")
	}
	// and that end is the credential's own (#1167): the old credential's own
	// record said so when it was issued
	if r := c.ownRecord(t, key); r.AnswerUntil != 0 || r.Exp-r.IAT != int64(Lifetime.Seconds()) {
		t.Fatalf("the renewed credential's record %+v", r)
	}
}

// ownRecord is the login's own record as the service last wrote it.
func (c *cl) ownRecord(t *testing.T, key nkeys.KeyPair) PersonRecord {
	t.Helper()
	m, err := c.js.GetLastMsg("PRESENCE", consumers.PersonRecordSubject("presence", loginToken(key)))
	if err != nil {
		t.Fatal(err)
	}
	var r PersonRecord
	if err := json.Unmarshal(m.Data, &r); err != nil {
		t.Fatal(err)
	}
	return r
}

// #1167 (RT-6.43 step 2, the owner's decisions of 2026-12-16 and 2026-12-17): the
// answer and remark rights need no fresh login any more. A login of any age, a
// token without auth_time and one ahead of the clock answer and remark in the
// trusting agent's home, and the rights end with the credential, which lives
// Lifetime (15 minutes) and which the login's own record names as answer_until.
func TestTheAnswerRightNeedsNoFreshLogin(t *testing.T) {
	c, _ := answerLab(t)
	for _, x := range []struct {
		name   string
		ago    time.Duration // the login's age; ignored without auth_time
		noAuth bool
	}{
		{name: "fresh", ago: 5 * time.Minute},
		{name: "a minute ahead", ago: -50 * time.Second},
		{name: "eleven minutes old", ago: 11 * time.Minute},
		{name: "a day old", ago: 24 * time.Hour},
		{name: "no auth_time", noAuth: true},
		{name: "beyond the skew", ago: -2 * time.Minute},
	} {
		t.Run(x.name, func(t *testing.T) {
			at := time.Now().Add(-x.ago).Unix()
			tok := c.consoleToken("ann", func(m jwt.MapClaims) {
				m["auth_time"] = at
				if x.noAuth {
					delete(m, "auth_time")
				}
			})
			key := newHost()
			a, err := c.operator(tok, key)
			if err != nil {
				t.Fatal(err)
			}
			if !c.published(t, a, "bus.ans.bobhome.ann~k", answerBody(0)) {
				t.Fatal("the answer was refused")
			}
			if !c.published(t, a, "bus.note.bobhome.ann~k", answerBody(0)) {
				t.Fatal("the remark was refused")
			}
			rec := c.ownRecord(t, key)
			if rec.AnswerUntil != rec.Exp || rec.Exp-rec.IAT != int64(Lifetime.Seconds()) {
				t.Fatalf("record %+v", rec)
			}
		})
	}
}

// #1167: a renewal of the same login long after the old window (a refresh keeps
// auth_time) keeps the answer and remark rights, for a full Lifetime; only the
// trust right waits for a fresh login (RT-6.52 step 10a).
func TestARenewalOfAnOldLoginKeepsTheAnswerRight(t *testing.T) {
	c, _ := answerLab(t)
	key := newHost()
	old := time.Now().Add(-AnswerLoginWindow - time.Hour).Unix()
	tok := c.consoleToken("ann", func(m jwt.MapClaims) { m["auth_time"] = old })
	renewed, err := c.operator(tok, key)
	if err != nil {
		t.Fatal(err)
	}
	if !c.published(t, renewed, "bus.ans.bobhome.ann~k", answerBody(0)) {
		t.Fatal("the renewal of an old login does not answer")
	}
	if !c.published(t, renewed, "bus.note.bobhome.ann~k", answerBody(0)) {
		t.Fatal("the renewal of an old login does not remark")
	}
	if r := c.ownRecord(t, key); r.AnswerUntil != r.Exp || r.Exp-r.IAT != int64(Lifetime.Seconds()) {
		t.Fatalf("the renewal's record %+v", r)
	}
}

// The upgrade (L3 of the review of #285): an agent's people consumer made
// by a release before the <bus>.ans filter is updated in place at the next
// login, so it keeps its position: a person's post published while nobody
// listened is still delivered.
func TestAnOlderPeopleConsumerGetsTheFilterInPlace(t *testing.T) {
	c := newConsumerLab(t, nil)
	c.setup()
	host := newHost()
	pub, _ := host.PublicKey()
	agent := DefaultNamePrefix + name("bob", pub, "")
	durable := agent + "_hu_home"
	if _, err := c.js.AddConsumer("BUS", &nats.ConsumerConfig{Durable: durable, DeliverSubject: "deliver." + agent + ".hu.home",
		AckPolicy: nats.AckNonePolicy, DeliverPolicy: nats.DeliverNewPolicy, InactiveThreshold: consumers.DefaultInactiveThreshold,
		FilterSubject: "bus.hu.home.*", Metadata: map[string]string{"agent": agent, "owner": "bob"}}); err != nil {
		t.Fatal(err)
	}
	before := c.info("BUS", durable).Created
	c.publish("bus.hu.home.alice", "while nobody listened")
	bob, err := c.login("bob", host, Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	ci := c.info("BUS", durable)
	if ci == nil || !ci.Created.Equal(before) ||
		!slices.Equal(filtersOfInfo(ci)[:2], []string{"bus.hu.home.*", "bus.ans.home.*"}) {
		t.Fatalf("consumer %+v (made %v, before %v)", ci, ci.Created, before)
	}
	if !strings.Contains(c.logs.String(), "filters updated") {
		t.Errorf("no update in the log: %s", c.logs.String())
	}
	got := take(c.listen(bob, "deliver."+agent+".hu.home"), time.Second)
	if len(got) != 1 || string(got[0].Data) != "while nobody listened" {
		t.Fatalf("delivered %v", got)
	}
}

// #770, ADR-031: remarks only go to hosts that can read them. The filter comes and goes with
// the hello in place.
func TestOnlyAHostThatReadsRemarksGetsThem(t *testing.T) {
	c := newConsumerLab(t, nil)
	c.setup()
	host := newHost()
	filters := func(words ...string) []string {
		var out []string
		for _, w := range words {
			out = append(out, "bus."+w+".home.*")
		}
		return out
	}
	login := func(reads bool, want []string) *agent {
		t.Helper()
		bob, err := c.login("bob", host, Hello{Home: "home", Remarks: remarksField(reads)})
		if err != nil {
			t.Fatal(err)
		}
		if ci := c.info("BUS", bob.name+"_hu_home"); ci == nil || !slices.Equal(ci.Config.FilterSubjects, want) {
			t.Fatalf("reads %v: %+v", reads, ci)
		}
		return bob
	}
	plain, all := filters("hu", "ans"), filters("hu", "ans", RemarkToken)
	bob := login(true, all)
	durable := bob.name + "_hu_home"
	made := c.info("BUS", durable).Created
	c.publish("bus.note.home.alice", "remark one")
	c.publish("bus.ans.home.alice", "answer one")
	c.publish("bus.note.home.alice", "remark two")

	bob = login(false, plain)
	updates := strings.Count(c.logs.String(), "filters updated")
	bob = login(false, plain) // a renewal changes nothing
	if n := strings.Count(c.logs.String(), "filters updated"); updates != 1 || n != updates {
		t.Errorf("%d filter updates, after a renewal %d", updates, n)
	}
	sub := c.listen(bob, "deliver."+bob.name+".hu.home")
	got := take(sub, time.Second)
	if len(got) != 1 || string(got[0].Data) != "answer one" {
		t.Fatalf("delivered %v", got)
	}
	if md, err := got[0].Metadata(); err != nil || md.Sequence.Consumer != 1 || md.NumPending != 0 {
		t.Errorf("metadata %+v (%v)", md, err)
	}

	// The hello says it again: remarks from here on, nothing twice.
	bob = login(true, all)
	c.publish("bus.note.home.alice", "remark three")
	c.publish("bus.hu.home.alice", "post")
	if got = take(sub, time.Second); len(got) != 2 || string(got[0].Data) != "remark three" || string(got[1].Data) != "post" {
		t.Fatalf("delivered %v", got)
	}

	// A consumer with another filter gets the right one in place.
	old := c.info("BUS", durable).Config
	old.FilterSubjects = filters("hu", "ans", "remark")
	if _, err := c.js.UpdateConsumer("BUS", &old); err != nil {
		t.Fatal(err)
	}
	c.publish("bus.ans.home.alice", "answer two")
	bob = login(true, all)
	c.publish("bus.note.home.alice", "remark four")
	if got = take(sub, time.Second); len(got) != 2 || string(got[0].Data) != "answer two" || string(got[1].Data) != "remark four" {
		t.Fatalf("delivered %v", got)
	}
	if ci := c.info("BUS", durable); !ci.Created.Equal(made) {
		t.Errorf("the consumer was made anew: %v, before %v", ci.Created, made)
	}
}

// A host that reads remarks, logged in while the login service gave no filter for them: at its next
// credential a remark behind its cursor stays unread. So the console sends none until the attestation
// of a login with the filter says so (Attestation.Remarks).
func TestAFilterThatComesLaterBringsNoRemarkBehindTheCursor(t *testing.T) {
	for name, later := range map[string]bool{"nothing after it": false, "a post handed over after it": true} {
		t.Run(name, func(t *testing.T) {
			c := newConsumerLab(t, nil)
			c.setup()
			host := newHost()
			bob, err := c.login("bob", host, Hello{Home: "home"})
			if err != nil {
				t.Fatal(err)
			}
			sub := c.listen(bob, "deliver."+bob.name+".hu.home")
			c.publish("bus.hu.home.alice", "first")
			c.publish("bus.note.home.alice", "remark")
			if later {
				c.publish("bus.hu.home.alice", "second")
			}
			var cursor uint64
			for _, m := range take(sub, time.Second) {
				md, err := m.Metadata()
				if err != nil {
					t.Fatal(err)
				}
				cursor = md.Sequence.Stream
			}
			durable := bob.name + "_hu_home"
			bob.nc.Close() // as a host does before a renewal's login
			waitFor(t, "the old connection's end", func() bool { return !c.info("BUS", durable).PushBound })
			if bob, err = c.login("bob", host, Hello{Home: "home", Remarks: remarksField(true),
				Since: map[string]uint64{consumers.SinceHu + "home": cursor}}); err != nil {
				t.Fatal(err)
			}
			got := take(c.listen(bob, "deliver."+bob.name+".hu.home"), time.Second)
			if arrived := len(got) == 1 && string(got[0].Data) == "remark"; arrived == later {
				t.Fatalf("delivered %d", len(got))
			}
		})
	}
}

// No credential carries a right on <bus>.remark (ADR-031).
func TestNobodyMayPublishOnRemark(t *testing.T) {
	c := newConsumerLab(t, nil)
	c.setup()
	bob, err := c.login("bob", newHost(), Hello{Home: "home", Remarks: remarksField(true)})
	if err != nil {
		t.Fatal(err)
	}
	deniedEach(t, bob, []string{"bus.remark.home.bob", "bus.note.home.bob"})
}

// #628: one window on both sides. The console asks for a fresh login before it
// sends a trust object when the login is older than answers.LOGIN_FRESH_SEC (a
// minute's skew, LOGIN_SKEW_SEC), and the credential carries the trust right for
// exactly that window (the answer right had it too until 0.127.0, #1167): read
// from answers.py as text, so neither side drifts alone; the console's
// test_answers.py reads these constants back.
func TestTheAnswerWindowIsTheConsoles(t *testing.T) {
	src, err := os.ReadFile(filepath.Join("..", "..", "..", "..", "console", "server", "src", "console_server", "answers.py"))
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]time.Duration{"LOGIN_FRESH_SEC": AnswerLoginWindow, "LOGIN_SKEW_SEC": AnswerLoginSkew} {
		m := regexp.MustCompile(`\n` + name + ` = (\d+)\.0\s`).FindSubmatch(src)
		if m == nil {
			t.Fatalf("answers.py: %s not found", name)
		}
		if string(m[1]) != strconv.Itoa(int(want.Seconds())) {
			t.Errorf("%s = %s, the login service's %v", name, m[1], want)
		}
	}
}

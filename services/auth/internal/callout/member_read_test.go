package callout

// The member's reader (ADR-035): a member of the bus who is no operator and whose console login
// names the kind person-read reads, through consumers of its own, its sphere and nothing else.
// Through the real server, with the real directory and trust index.

import (
	"encoding/base64"
	"errors"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	natsjwt "github.com/nats-io/jwt/v2"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/notices"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

// memberLab is answerLab's directory (ann, anchor ann.k; agent-bob1 of bob.k trusts ann in
// bobhome, a guest in guestx; agent-cat1 in cathome; the public channel open) with ann's sphere:
// her own home annown with her agent agent-ann1 (a guest in guestg), her agent agent-ann2 whose
// home is the public channel foreignhome, which she does not belong to (an agent's home needs only
// to be public or to have its owner as a member), the home memberhome she is a
// member of with agent-x1 of x.k, a public home pubmember she is a member of, a halted home she is
// a member of with agent-h1, and agent-g1 of g.k whose home is guestg.
func memberLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := answerLab(t)
	for _, ch := range []directory.Channel{
		{Name: "annown", Owner: "sub-ann", Members: []string{"sub-ann"}},
		{Name: "memberhome", Owner: "sub-x", Members: []string{"sub-x", "sub-ann"}},
		{Name: "pubmember", Owner: "sub-x", Public: true, Members: []string{"sub-ann"}},
		{Name: "halted", Owner: "sub-x", Members: []string{"sub-ann"}, Halt: &directory.Halt{By: "sub-x", At: time.Now()}},
		{Name: "bobhome", Owner: "sub-bob", Members: []string{"sub-bob"}},
		{Name: "guestg", Owner: "sub-g", Members: []string{"sub-g"}},
		{Name: "foreignhome", Owner: "sub-x", Public: true, Members: []string{"sub-x"}},
	} {
		if _, err := dir.PutChannel(ctx5(t), ch, 0); err != nil {
			t.Fatal(err)
		}
	}
	exp := time.Now().Add(Lifetime).Unix()
	for _, r := range []directory.AgentTrust{
		{Agent: "agent-ann1", Owner: "ann.k", Channels: []string{"annown", "guestg"}, Home: "annown", Exp: exp, Iat: 3},
		{Agent: "agent-ann2", Owner: "ann.k", Channels: []string{"foreignhome"}, Home: "foreignhome", Exp: exp, Iat: 1},
		{Agent: "agent-x1", Owner: "x.k", Channels: []string{"memberhome"}, Home: "memberhome", Exp: exp, Iat: 2},
		{Agent: "agent-h1", Owner: "x.k", Channels: []string{"halted"}, Home: "halted", Exp: exp, Iat: 2},
		{Agent: "agent-g1", Owner: "g.k", Channels: []string{"guestg"}, Home: "guestg", Exp: exp, Iat: 2},
		{Agent: "agent-old", Owner: "x.k", Channels: []string{"memberhome"}, Home: "memberhome", Exp: time.Now().Add(-25 * time.Hour).Unix()},
		// ended an hour ago: in the sphere after the running agents, for its last presence (#1547)
		{Agent: "agent-ended", Owner: "x.k", Channels: []string{"memberhome"}, Home: "memberhome", Exp: time.Now().Add(-time.Hour).Unix()},
	} {
		if err := dir.PutAgentTrust(ctx5(t), r); err != nil {
			t.Fatal(err)
		}
	}
	return c, dir
}

// memberTok is a console token of ann as a member who is no operator.
func (c *cl) memberTok(edit func(jwt.MapClaims)) string {
	return c.consoleToken("ann", func(m jwt.MapClaims) {
		m["groups"] = []string{testrealm.MemberGroup}
		if edit != nil {
			edit(m)
		}
	})
}

// reader connects as the console's server does for a member's reading login: its key, the bare
// access token and the kind as the connect option name.
func (c *cl) reader(tok, kind string, key nkeys.KeyPair) (*agent, error) {
	c.t.Helper()
	pub, _ := key.PublicKey()
	a := &agent{name: "person-ann~k", errs: make(chan error, 16)}
	nc, err := nats.Connect(c.url, nats.Nkey(pub, key.Sign), nats.Token(tok), nats.Name(kind), nats.Timeout(operatorWait),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, err error) { a.errs <- err }), nats.MaxReconnects(0))
	if err != nil {
		return nil, err
	}
	c.t.Cleanup(nc.Close)
	a.nc = nc
	return a, nil
}

func TestAMembersReaderReadsTheirSphereAndNothingElse(t *testing.T) {
	c, _ := memberLab(t)
	key := newHost()
	a, err := c.reader(c.memberTok(nil), MemberReadKind, key)
	if err != nil {
		t.Fatalf("a member naming the read kind was refused: %v", err)
	}
	login := loginToken(key)
	pres, stats := consumers.PersonConsumerNames("person-ann~k", login)
	ci := c.info("PRESENCE", pres)
	if ci == nil {
		t.Fatal("no presence consumer: NATS refused its filters?")
	}
	// her own agent by its exact subject (no presence.ann~k.*, which would overlap), the agent of
	// memberhome, never agent-bob1 (trusts her only), agent-cat1, agent-g1 (her agent is only a
	// guest in guestg), agent-h1 (a halted home) or agent-old (a day past its
	// expiry); agent-ended (an hour past it) after the running agents; of her
	// own agents alone also the machine record (#1623), never of the sphere's
	// other agents
	want := []string{"presence.person." + login + ".v1",
		"presence.ann~k.agent-ann1", "presence.machine.ann~k.agent-ann1", "presence.attest.agent-ann1.v1",
		"presence.ann~k.agent-ann2", "presence.machine.ann~k.agent-ann2", "presence.attest.agent-ann2.v1",
		"presence.x~k.agent-x1", "presence.attest.agent-x1.v1",
		"presence.x~k.agent-ended", "presence.attest.agent-ended.v1",
		"presence.crown.annown.*", "presence.member.annown.*", "presence.ask.annown.*", "presence.askhint.annown.*", "presence.askrefused.annown.*",
		"presence.wish.annown.>", "presence.role.annown.*", // the steering roles (RT-6.70 step 3)
		"presence.crown.memberhome.*", "presence.member.memberhome.*", "presence.ask.memberhome.*", "presence.askhint.memberhome.*", "presence.askrefused.memberhome.*",
		"presence.wish.memberhome.>", "presence.role.memberhome.*",
		"presence.crown.pubmember.*", "presence.member.pubmember.*", "presence.ask.pubmember.*", "presence.askhint.pubmember.*", "presence.askrefused.pubmember.*",
		"presence.wish.pubmember.>", "presence.role.pubmember.*"}
	if !slices.Equal(ci.Config.FilterSubjects, want) || ci.Config.DeliverSubject != "deliver.person."+login+".presence" ||
		ci.Config.DeliverPolicy != nats.DeliverLastPerSubjectPolicy || ci.Config.AckPolicy != nats.AckNonePolicy ||
		ci.Config.InactiveThreshold != 15*time.Minute {
		t.Fatalf("presence consumer %+v\nwant filters %v", ci.Config, want)
	}
	if si := c.info("STATS", stats); si != nil {
		t.Fatalf("a member's login has a stats consumer: %+v", si.Config)
	}
	if ni := c.info(notices.Stream, consumers.PersonNoticesName("person-ann~k", login)); ni == nil ||
		!slices.Equal(ni.Config.FilterSubjects, []string{notices.Filter("ann.k")}) {
		t.Fatalf("notices consumer %+v", ni)
	}
	// the goal records and ask cards of the homes she belongs to (not foreignhome, her agent's home)
	if gi := c.info("GOALS", consumers.PersonGoalsName("person-ann~k", login)); gi == nil ||
		!slices.Equal(gi.Config.FilterSubjects, []string{"goals.annown.v1", "goals.memberhome.v1", "goals.pubmember.v1"}) {
		t.Fatalf("goals consumer %+v", gi)
	}
	if ki := c.info("ASKCARDS", consumers.PersonAskCardsName("person-ann~k", login)); ki == nil ||
		!slices.Equal(ki.Config.FilterSubjects, []string{"askcards.annown.*.*", "askcards.memberhome.*.*", "askcards.pubmember.*.*"}) {
		t.Fatalf("askcards consumer %+v", ki)
	}

	got := c.listen(a, "deliver.person."+login+".presence")
	inside := []string{"presence.ann~k.agent-ann1", "presence.ann~k.agent-ann2", "presence.x~k.agent-x1", "presence.attest.agent-x1.v1",
		"presence.ask.memberhome.agent-x1", "presence.crown.annown.agent-ann1", "presence.member.pubmember.agent-x1",
		"presence.x~k.agent-ended", "presence.attest.agent-ended.v1",
		"presence.machine.ann~k.agent-ann1", "presence.machine.ann~k.agent-ann2"} // #1623: her own agents' machines
	outside := []string{"presence.bob~k.agent-bob1", "presence.cat~k.agent-cat1", "presence.g~k.agent-g1",
		"presence.x~k.agent-h1", "presence.x~k.agent-old", "presence.attest.agent-bob1.v1",
		"presence.machine.x~k.agent-x1", "presence.machine.x~k.agent-ended", "presence.machine.bob~k.agent-bob1",
		"presence.ask.bobhome.agent-bob1", "presence.ask.guestx.agent-bob1", "presence.member.guestg.agent-ann1",
		"presence.crown.open.agent-cat1", "presence.ask.halted.agent-h1", "presence.ann~k.agent-other",
		"presence.ask.foreignhome.agent-ann2", "presence.crown.foreignhome.agent-ann2"}
	for _, s := range slices.Concat(inside, outside) {
		if err := c.nc.Publish(s, []byte(`{"v":1}`)); err != nil {
			t.Fatal(err)
		}
	}
	seen := map[string]bool{}
	for quiet := time.After(2 * time.Second); ; {
		select {
		case m := <-got:
			seen[m.Subject] = true
			continue
		case <-quiet:
		}
		break
	}
	for _, s := range inside {
		if !seen[s] {
			t.Errorf("%s not delivered", s)
		}
	}
	for _, s := range outside {
		if seen[s] {
			t.Errorf("%s delivered", s)
		}
	}
}

func TestAMembersReaderPublishesOnlyItsSeenAndAnswersAndSubscribesOnlyItsOwnDeliverSubjects(t *testing.T) {
	c, _ := memberLab(t)
	key := newHost()
	a, err := c.reader(c.memberTok(nil), MemberReadKind, key)
	if err != nil {
		t.Fatal(err)
	}
	login := loginToken(key)
	if err := a.nc.Publish(notices.ConfirmSubject("ann~k", login), []byte(`{"v":1,"key":"x"}`)); err != nil {
		t.Fatal(err)
	}
	if a.denied(t) {
		t.Fatal("the own confirmation subject refused")
	}
	// bus.ans.annown.ann~k, her own agent's home, is hers to answer since #1341 (member_answer_test.go)
	for _, s := range []string{"bus.note.annown.ann~k", "bus.ans.memberhome.ann~k",
		"trust.annown.ann~k", "notice.confirm.bob.x", notices.ConfirmSubject("ann~k", loginToken(newHost())),
		"presence.ann~k.person-ann~k", "bus.ch.annown.person-ann~k", "stats.person-ann~k",
		"$JS.API.CONSUMER.CREATE.PRESENCE.x", "$JS.API.STREAM.INFO.PRESENCE", "_INBOX.x"} {
		if err := a.nc.Publish(s, nil); err != nil {
			t.Fatal(err)
		}
		if !a.denied(t) {
			t.Errorf("publish %s allowed", s)
		}
	}
	for _, s := range []string{"deliver.person." + login + ".stats", "deliver.person." + loginToken(newHost()) + ".presence",
		"presence.>", "stats.>", "_INBOX.>", ">"} {
		if _, err := a.nc.Subscribe(s, func(*nats.Msg) {}); err != nil {
			t.Fatal(err)
		}
		if !a.denied(t) {
			t.Errorf("subscribe %s allowed", s)
		}
	}
}

func TestTheReadKindChoosesOnlyBetweenAMembersOwnRights(t *testing.T) {
	c, _ := memberLab(t)
	// without the kind, or with another one: the send-only credential, as before (it subscribes to nothing)
	for _, kind := range []string{"", "person-send", "operator"} {
		key := newHost()
		a, err := c.reader(c.memberTok(nil), kind, key)
		if err != nil {
			continue // no trust right in this lab's homes: refused as before, also fine
		}
		if _, err := a.nc.Subscribe("deliver.person."+loginToken(key)+".presence", func(*nats.Msg) {}); err != nil {
			t.Fatal(err)
		}
		if !a.denied(t) {
			t.Errorf("kind %q gave a reading credential", kind)
		}
		pres, _ := consumers.PersonConsumerNames("person-ann~k", loginToken(key))
		if c.info("PRESENCE", pres) != nil {
			t.Errorf("kind %q made a presence consumer", kind)
		}
	}
	// an operator naming the kind gets the operator's reader, unchanged
	key := newHost()
	if _, err := c.reader(c.consoleToken("ann", nil), MemberReadKind, key); err != nil {
		t.Fatal(err)
	}
	pres, stats := consumers.PersonConsumerNames("person-ann~k", loginToken(key))
	if ci := c.info("PRESENCE", pres); ci == nil || !slices.Contains(ci.Config.FilterSubjects, "presence.*.*") {
		t.Fatalf("an operator's presence consumer %+v", ci)
	}
	if c.info("STATS", stats) == nil {
		t.Fatal("an operator naming the kind lost the stats consumer")
	}
}

func TestWhoIsNoMemberOrIsBrakedGetsNoMembersReader(t *testing.T) {
	c, _ := memberLab(t)
	for name, tok := range map[string]string{
		"no member group": c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = []string{} }),
		"another client":  c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = []string{testrealm.MemberGroup}; m["azp"] = "other" }),
	} {
		if _, err := c.reader(tok, MemberReadKind, newHost()); err == nil {
			t.Errorf("%s: a reader was issued", name)
		}
	}
	setBrake(t, c.brake, "sub:sub-ann\n")
	seen := len(c.logs.String())
	if _, err := c.reader(c.memberTok(nil), MemberReadKind, newHost()); err == nil {
		t.Error("a braked member got a reader")
	}
	if !strings.Contains(c.logs.String()[seen:], ErrStopped.Error()) {
		t.Errorf("the log does not name the brake: %s", c.logs.String()[seen:])
	}
}

func TestAMemberWithAnEmptySphereReadsOnlyTheirOwnRecords(t *testing.T) {
	c, _ := answerLab(t)
	key := newHost()
	if _, err := c.reader(c.memberTok(nil), MemberReadKind, key); err != nil {
		t.Fatal(err)
	}
	login := loginToken(key)
	pres, _ := consumers.PersonConsumerNames("person-ann~k", login)
	ci := c.info("PRESENCE", pres)
	if ci == nil || !slices.Equal(ci.Config.FilterSubjects, []string{"presence.person." + login + ".v1"}) {
		t.Fatalf("presence consumer %+v", ci)
	}
	for _, f := range ci.Config.FilterSubjects {
		if strings.Contains(f, "*") || strings.Contains(f, ">") {
			t.Fatalf("a wildcard filter %s", f)
		}
	}
	// no goals or askcards consumer without a home, and their subjects denied
	if c.info("GOALS", consumers.PersonGoalsName("person-ann~k", login)) != nil ||
		c.info("ASKCARDS", consumers.PersonAskCardsName("person-ann~k", login)) != nil {
		t.Fatal("a records consumer without a home")
	}
}

// A refusal on the member's path is the person's to bear: their own bucket of readers counts every
// attempt first, and the source (the console gateway's one address) pays one token a request, no
// failure weight on top, or one member would lock every operator's connect out.
func TestAMemberOverTheirReaderLimitIsRefusedWithoutChargingTheSource(t *testing.T) {
	c, _ := memberLab(t)
	c.svc.limit = limited(Limit{Rate: 1, Burst: 30})
	c.svc.readers = newSenders(Limit{})
	key := newHost()
	tok := c.memberTok(nil)
	now := time.Now()
	host := "198.51.100.10"
	one := func() error {
		srv, _ := nkeys.CreateServer()
		pub, _ := key.PublicKey()
		sig, _ := key.Sign([]byte("nonce-read"))
		req, err := c.svc.request(serverRequest(t, srv, func(q *natsjwt.AuthorizationRequestClaims) {
			q.ClientInformation.Nonce, q.ClientInformation.Host = "nonce-read", host
			q.ConnectOptions.Nkey, q.ConnectOptions.Token, q.ConnectOptions.Name = pub, tok, MemberReadKind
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
			t.Fatalf("reader %d: %v", i+1, err)
		}
	}
	if err := one(); !errors.Is(err, ErrTooManyReads) || !ownFault(err) {
		t.Fatalf("over the limit: %v (own fault %v)", err, ownFault(err))
	}
	if n := admits(c.svc.limit, host, now); n < 20 {
		t.Errorf("the source has %d tokens left of 30 after 7 requests: the refusal was charged to it", n)
	}
	// a refusal after the token (here no member group) is the person's too
	if !ownFault(chargedToPerson{ErrNotMember}) {
		t.Error("a member's refusal is charged to the source")
	}
}

// A login that read as an operator and comes back as a member (the group taken away) keeps no
// stats consumer, and its presence and records consumers are narrowed to the member's sphere.
func TestALoginThatWasAnOperatorIsNarrowedWhenItReadsAsAMember(t *testing.T) {
	c, _ := memberLab(t)
	key := newHost()
	op, err := c.reader(c.consoleToken("ann", nil), "", key)
	if err != nil {
		t.Fatal(err)
	}
	login := loginToken(key)
	pres, stats := consumers.PersonConsumerNames("person-ann~k", login)
	if c.info("STATS", stats) == nil {
		t.Fatal("the operator's login has no stats consumer")
	}
	op.nc.Close()
	if _, err := c.reader(c.memberTok(nil), MemberReadKind, key); err != nil {
		t.Fatal(err)
	}
	if c.info("STATS", stats) != nil {
		t.Fatal("the member's login kept the operator's stats consumer")
	}
	ci := c.info("PRESENCE", pres)
	if ci == nil || slices.Contains(ci.Config.FilterSubjects, "presence.*.*") || slices.Contains(ci.Config.FilterSubjects, "presence.attest.*.v1") {
		t.Fatalf("presence consumer not narrowed: %+v", ci)
	}
	if ki := c.info("ASKCARDS", consumers.PersonAskCardsName("person-ann~k", login)); ki == nil ||
		slices.Contains(ki.Config.FilterSubjects, "askcards.open.*.*") || slices.Contains(ki.Config.FilterSubjects, "askcards.bobhome.*.*") {
		t.Fatalf("askcards consumer not narrowed: %+v", ki)
	}
}

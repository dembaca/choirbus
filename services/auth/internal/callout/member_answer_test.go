package callout

// #1341 (ADR-035 point 4 as amended, RT-6.43): a member's reader answers the asks of the agents
// that are the member's or trust them, in the homes of their sphere only, under their own anchor;
// no remark, no trust subject. Through the real server, with the real directory and trust index.

import (
	"slices"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/notices"
)

// memberAnswerLab is memberLab with agent-x2 of x.k, which trusts ann, in memberhome (her
// sphere) and agent-h2 of x.k, which trusts her too, in the halted home.
func memberAnswerLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := memberLab(t)
	exp := time.Now().Add(Lifetime).Unix()
	for _, r := range []directory.AgentTrust{
		{Agent: "agent-x2", Owner: "x.k", Trusted: []string{"ann.k"}, Channels: []string{"memberhome"}, Home: "memberhome", Exp: exp, Iat: 4},
		{Agent: "agent-h2", Owner: "x.k", Trusted: []string{"ann.k"}, Channels: []string{"halted"}, Home: "halted", Exp: exp, Iat: 4},
	} {
		if err := dir.PutAgentTrust(ctx5(t), r); err != nil {
			t.Fatal(err)
		}
	}
	return c, dir
}

func TestAMemberAnswersInTheirSphereOnlyUnderTheirOwnAnchor(t *testing.T) {
	c, _ := memberAnswerLab(t)
	key := newHost()
	a, err := c.reader(c.memberTok(nil), MemberReadKind, key)
	if err != nil {
		t.Fatal(err)
	}
	// her own agent's home and a home of her sphere whose agent trusts her
	for _, s := range []string{"bus.ans.annown.ann~k", "bus.ans.memberhome.ann~k"} {
		if !c.published(t, a, s, answerBody(0)) {
			t.Errorf("answer on %s refused", s)
		}
	}
	deniedEach(t, a, []string{
		"bus.note.annown.ann~k", "bus.note.memberhome.ann~k", // no remark for members
		"bus.ans.bobhome.ann~k",     // agent-bob1 trusts her, but bobhome is not her sphere's
		"bus.ans.foreignhome.ann~k", // her own agent's home, which she does not belong to
		"bus.ans.halted.ann~k",      // a halted home
		"bus.ans.guestg.ann~k",      // an agent that is not hers and does not trust her
		"bus.ans.annown.bob~k",      // another anchor
		"bus.ans.annown.*", "bus.ans.>", "trust.annown.ann~k",
	})
	if r := c.ownRecord(t, key); r.AnswerUntil != r.Exp || r.Exp-r.IAT > int64(Lifetime.Seconds()) {
		t.Errorf("the record's answer_until %d, its exp %d", r.AnswerUntil, r.Exp)
	}
}

func TestAMemberWhoLeftAHomeAnswersThereNoMoreWithTheNextCredential(t *testing.T) {
	c, dir := memberAnswerLab(t)
	ch, rev, ok, err := dir.Channel(ctx5(t), "memberhome")
	if err != nil || !ok {
		t.Fatal(ok, err)
	}
	ch.Members = slices.DeleteFunc(ch.Members, func(m string) bool { return m == "sub-ann" })
	if _, err := dir.PutChannel(ctx5(t), ch, rev); err != nil {
		t.Fatal(err)
	}
	a, err := c.reader(c.memberTok(nil), MemberReadKind, newHost())
	if err != nil {
		t.Fatal(err)
	}
	if !c.published(t, a, "bus.ans.annown.ann~k", answerBody(0)) {
		t.Error("her own home refused")
	}
	deniedEach(t, a, []string{"bus.ans.memberhome.ann~k"}) // a home she left
}

// memberEndedLab is memberLab with agents of x.k that trust ann and whose credential ended (#1547):
// agent-e1 an hour ago in memberhome, agent-e2 a day ago in pubmember, agent-e3 an hour ago in the
// halted home.
func memberEndedLab(t *testing.T) (*cl, *directory.Store) {
	t.Helper()
	c, dir := memberLab(t)
	now := time.Now()
	for _, r := range []directory.AgentTrust{
		{Agent: "agent-e1", Owner: "x.k", Trusted: []string{"ann.k"}, Channels: []string{"memberhome"}, Home: "memberhome", Exp: now.Add(-time.Hour).Unix(), Iat: 4},
		{Agent: "agent-e2", Owner: "x.k", Trusted: []string{"ann.k"}, Channels: []string{"pubmember"}, Home: "pubmember", Exp: now.Add(-24*time.Hour - time.Minute).Unix(), Iat: 4},
		{Agent: "agent-e3", Owner: "x.k", Trusted: []string{"ann.k"}, Channels: []string{"halted"}, Home: "halted", Exp: now.Add(-time.Hour).Unix(), Iat: 4},
	} {
		if err := dir.PutAgentTrust(ctx5(t), r); err != nil {
			t.Fatal(err)
		}
	}
	return c, dir
}

// #1547 (RT-6.43): the right to answer an agent's ask lasts a day past the agent's last
// credential: a member answers in the home of an agent that ended an hour ago, not in one a day
// past nor in a halted home.
func TestAMemberAnswersAnEndedAgentForADay(t *testing.T) {
	c, _ := memberEndedLab(t)
	a, err := c.reader(c.memberTok(nil), MemberReadKind, newHost())
	if err != nil {
		t.Fatal(err)
	}
	if !c.published(t, a, "bus.ans.memberhome.ann~k", answerBody(0)) {
		t.Error("an hour past the agent's expiry: answer refused")
	}
	deniedEach(t, a, []string{"bus.ans.pubmember.ann~k", "bus.ans.halted.ann~k"})
}

// #1547: a halted home and a removed member end the longer right at the next credential.
func TestAHaltOrARemovalEndsTheEndedAgentsAnswerRight(t *testing.T) {
	for name, change := range map[string]func(*directory.Channel){
		"halted": func(ch *directory.Channel) { ch.Halt = &directory.Halt{By: "sub-x", At: time.Now()} },
		"removed": func(ch *directory.Channel) {
			ch.Members = slices.DeleteFunc(ch.Members, func(m string) bool { return m == "sub-ann" })
		},
	} {
		t.Run(name, func(t *testing.T) {
			c, dir := memberEndedLab(t)
			a, err := c.reader(c.memberTok(nil), MemberReadKind, newHost())
			if err != nil || !c.published(t, a, "bus.ans.memberhome.ann~k", answerBody(0)) {
				t.Fatalf("before: answer refused, %v", err)
			}
			ch, rev, ok, err := dir.Channel(ctx5(t), "memberhome")
			if err != nil || !ok {
				t.Fatal(ok, err)
			}
			change(&ch)
			if _, err := dir.PutChannel(ctx5(t), ch, rev); err != nil {
				t.Fatal(err)
			}
			b, err := c.reader(c.memberTok(nil), MemberReadKind, newHost())
			if err != nil {
				t.Fatal(err)
			}
			deniedEach(t, b, []string{"bus.ans.memberhome.ann~k"})
		})
	}
}

// deniedEach fails for each subject whose publish the server takes.
func deniedEach(t *testing.T, a *agent, subjects []string) {
	t.Helper()
	for _, s := range subjects {
		if err := a.nc.Publish(s, answerBody(0)); err != nil {
			t.Fatal(err)
		}
		if !a.denied(t) {
			t.Errorf("publish %s allowed", s)
		}
	}
}

func TestWithoutAnAnswerableHomeTheMembersReaderPublishesOnlyItsSeen(t *testing.T) {
	p := memberPermissions("bus", "ann~k", "login", memberAnswer{}, wishRight{}, "")
	if got := p.Pub.Allow; len(got) != 1 || got[0] != notices.ConfirmSubject("ann~k", "login") {
		t.Errorf("publish rights %v", got)
	}
	// with the request prefix, the chat link request of this login under the anchor
	// comes with the Seen (#796: a member is the console's main reader)
	p = memberPermissions("bus", "ann~k", "login", memberAnswer{}, wishRight{}, "req")
	if got := p.Pub.Allow; !slices.Equal([]string(got), []string{
		notices.ConfirmSubject("ann~k", "login"), "req.chatlinks.ann~k.login"}) {
		t.Errorf("publish rights %v", got)
	}
	p = memberPermissions("bus", "ann~k", "login", memberAnswer{homes: []string{"annown"}}, wishRight{}, "")
	if got := p.Pub.Allow; !slices.Equal([]string(got), []string{notices.ConfirmSubject("ann~k", "login"), "bus.ans.annown.ann~k"}) {
		t.Errorf("publish rights %v", got)
	}
}

func TestInSphereKeepsOnlyTheSpheresHomes(t *testing.T) {
	if got := inSphere([]string{"annown", "bobhome", "memberhome"}, []string{"memberhome", "annown", "pubmember"}); !slices.Equal(got, []string{"annown", "memberhome"}) {
		t.Errorf("inSphere %v", got)
	}
	if got := inSphere(nil, []string{"annown"}); len(got) != 0 {
		t.Errorf("inSphere of nothing %v", got)
	}
}

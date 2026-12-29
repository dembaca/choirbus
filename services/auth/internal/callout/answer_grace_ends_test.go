package callout

// #1547, RISK-56: the day an ended agent's asks may still be answered is a day of the agent's
// record only. Everything else that ends an answer right ends this one too, at the next
// credential: a halted or retired home, a member who was removed from the home or from the bus.

import (
	"slices"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/golang-jwt/jwt/v5"
)

// closings close a home for writes.
var closings = map[string]func(*directory.Channel){
	"halted":  func(ch *directory.Channel) { ch.Halt = &directory.Halt{By: "sub-x", At: time.Now()} },
	"retired": func(ch *directory.Channel) { ch.Retired = &directory.Retired{By: "sub-x", At: time.Now()} },
}

// changeHome applies change to the home name.
func changeHome(t *testing.T, dir *directory.Store, name string, change func(*directory.Channel)) {
	t.Helper()
	ch, rev, ok, err := dir.Channel(ctx5(t), name)
	if err != nil || !ok {
		t.Fatal(name, ok, err)
	}
	change(&ch)
	if _, err := dir.PutChannel(ctx5(t), ch, rev); err != nil {
		t.Fatal(err)
	}
}

// withoutAnn removes ann from a home's members.
func withoutAnn(ch *directory.Channel) {
	ch.Members = slices.DeleteFunc(ch.Members, func(m string) bool { return m == "sub-ann" })
}

// answerRights are the answer and remark subjects the login of key holds for home.
func (c *cl) answerRights(t *testing.T, a *agent, home string) (answer, remark bool) {
	t.Helper()
	return c.published(t, a, AnswerSubject("bus", home, "ann~k"), answerBody(0)),
		c.published(t, a, RemarkSubject("bus", home, "ann~k"), answerBody(0))
}

// An operator's answer and remark right for an ended agent ends with a halted or retired home.
func TestAClosedHomeEndsAnOperatorsRightForAnEndedAgent(t *testing.T) {
	for name, closing := range closings {
		t.Run(name, func(t *testing.T) {
			c, dir := answerLab(t)
			if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "cathome", Owner: "sub-cat"}, 0); err != nil {
				t.Fatal(err)
			}
			if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-cat1", Owner: "cat.k", Trusted: []string{"ann.k"},
				Channels: []string{"cathome"}, Home: "cathome", Exp: time.Now().Add(-time.Hour).Unix()}); err != nil {
				t.Fatal(err)
			}
			login := func() *agent {
				t.Helper()
				a, err := c.operator(c.consoleToken("ann", nil), newHost())
				if err != nil {
					t.Fatal(err)
				}
				return a
			}
			if answer, remark := c.answerRights(t, login(), "cathome"); !answer || !remark {
				t.Fatalf("before: answer %v, remark %v", answer, remark)
			}
			changeHome(t, dir, "cathome", closing)
			if answer, remark := c.answerRights(t, login(), "cathome"); answer || remark {
				t.Fatalf("closed: answer %v, remark %v", answer, remark)
			}
		})
	}
}

// A member's answer right for an ended agent ends with a retired home (a halted one:
// TestAHaltOrARemovalEndsTheEndedAgentsAnswerRight), and the home's ended agents leave the sphere.
func TestARetiredHomeEndsAMembersRightForAnEndedAgent(t *testing.T) {
	c, dir := memberEndedLab(t)
	changeHome(t, dir, "memberhome", closings["retired"])
	a, err := c.reader(c.memberTok(nil), MemberReadKind, newHost())
	if err != nil {
		t.Fatal(err)
	}
	deniedEach(t, a, []string{"bus.ans.memberhome.ann~k"})
	wantNoEnded(t, dir, "agent-e1")
}

// A member removed from a home keeps no right there, their own ended agent's asks included.
func TestARemovedMemberAnswersNoEndedAgentThere(t *testing.T) {
	c, dir := memberEndedLab(t)
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-e4", Owner: "ann.k", Channels: []string{"memberhome"},
		Home: "memberhome", Exp: time.Now().Add(-time.Hour).Unix()}); err != nil {
		t.Fatal(err)
	}
	changeHome(t, dir, "memberhome", withoutAnn)
	a, err := c.reader(c.memberTok(nil), MemberReadKind, newHost())
	if err != nil {
		t.Fatal(err)
	}
	deniedEach(t, a, []string{"bus.ans.memberhome.ann~k"})
	wantNoEnded(t, dir, "agent-e1") // another's ended agent in the home they left
}

// A person removed from the bus's member group gets no credential at all, operator or not, so
// an ended agent's record gives them nothing.
func TestAPersonRemovedFromTheBusAnswersNoEndedAgent(t *testing.T) {
	c, _ := memberEndedLab(t)
	if _, err := c.operator(c.consoleToken("ann", nil), newHost()); err != nil {
		t.Fatal(err)
	}
	for name, groups := range map[string][]string{"an operator": {operators}, "a member": {}} {
		gone := c.consoleToken("ann", func(m jwt.MapClaims) { m["groups"] = groups })
		if _, err := c.operator(gone, newHost()); err == nil {
			t.Errorf("%s removed from the member group still logs in", name)
		}
		if _, err := c.reader(gone, MemberReadKind, newHost()); err == nil {
			t.Errorf("%s removed from the member group still reads", name)
		}
	}
}

// wantNoEnded fails when ann's sphere still names agent among the ended ones.
func wantNoEnded(t *testing.T, dir *directory.Store, agent string) {
	t.Helper()
	sp, err := directory.Persons{Store: dir}.Sphere(ctx5(t), "sub-ann")
	if err != nil {
		t.Fatal(err)
	}
	if slices.ContainsFunc(sp.Ended, func(a directory.SphereAgent) bool { return a.Name == agent }) {
		t.Errorf("%s still in the sphere: %v", agent, sp.Ended)
	}
}

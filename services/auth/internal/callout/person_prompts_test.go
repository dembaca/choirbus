package callout

import (
	"errors"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// Console permission prompts (ADR-015 amendment, RT-6.43): the bridge publishes one record per
// agent on <prompt>.<owner>.<agent>; a console login makes one prompts consumer on PROMPTS,
// filtered to its own anchor's token alone, delivered on deliver.person.<login>.prompts, which
// only that login may subscribe.

// A login's consumer names its own anchor token only, from the start of the stream, in memory;
// another login of the same person gets its own consumer and deliver subject, and no login may
// read the other's subject.
func TestAPersonsPromptsConsumerFiltersOnItsOwnAnchorOnly(t *testing.T) {
	c, fp := personLab(t)
	fp.see("home")
	keyA, keyB := newHost(), newHost()
	a, err := c.operator(c.consoleToken("ann", nil), keyA)
	if err != nil {
		t.Fatal(err)
	}
	b, err := c.operator(c.consoleToken("ann", nil), keyB)
	if err != nil {
		t.Fatal(err)
	}
	la, lb := loginToken(keyA), loginToken(keyB)
	ca := c.info(consumers.PromptsStream, consumers.PersonPromptsName("person-ann~k", la))
	cb := c.info(consumers.PromptsStream, consumers.PersonPromptsName("person-ann~k", lb))
	if ca == nil || cb == nil {
		t.Fatalf("consumers: %+v %+v", ca, cb)
	}
	if got := strings.Join(ca.Config.FilterSubjects, " ") + ca.Config.FilterSubject; !strings.HasPrefix(got, "prompt.") ||
		strings.ContainsAny(got, ">") || strings.Count(got, "*") != 1 || !strings.HasSuffix(got, ".*") || strings.Contains(got, " ") {
		t.Fatalf("the filter %q", got)
	}
	if !ca.Config.MemoryStorage || ca.Config.DeliverSubject != consumers.PersonDeliver(la, "prompts") ||
		ca.Config.AckPolicy != nats.AckNonePolicy || ca.Config.DeliverPolicy != nats.DeliverByStartTimePolicy ||
		ca.Config.Metadata["person"] != "person-ann~k" || ca.Config.Metadata["agent"] != "" {
		t.Fatalf("the consumer's settings: %+v", ca.Config)
	}
	if ca.Config.DeliverSubject == cb.Config.DeliverSubject || ca.Config.Durable == cb.Config.Durable {
		t.Fatal("two logins share a deliver subject or a name")
	}
	if _, err := a.nc.SubscribeSync(consumers.PersonDeliver(la, "prompts")); err != nil || a.denied(t) {
		t.Fatalf("a login may not read its own prompts subject: %v", err)
	}
	if _, err := b.nc.SubscribeSync(consumers.PersonDeliver(la, "prompts")); err != nil {
		t.Fatal(err)
	}
	if !b.denied(t) {
		t.Fatal("a login may read another login's prompts subject")
	}
}

// #1380 (RT-6.43, the amendment of 2026-12-23 to ADR-022, point 4): a prompt's full text lies
// beside the record on <prompt>.<owner>.<agent>~<request id>~<part>. The filter a login has
// takes these subjects under its own anchor's token and no other's, for an operator and for a
// member's reader alike.
func TestAPromptsTextSubjectsReachTheOwnersLoginOnly(t *testing.T) {
	for name, login := range map[string]func(*cl, nkeys.KeyPair) (*agent, error){
		"an operator": func(c *cl, key nkeys.KeyPair) (*agent, error) {
			return c.operator(c.consoleToken("ann", nil), key)
		},
		"a member's reader": func(c *cl, key nkeys.KeyPair) (*agent, error) {
			return c.reader(c.memberTok(nil), MemberReadKind, key)
		},
	} {
		t.Run(name, func(t *testing.T) {
			c, _ := memberLab(t)
			own := []string{"prompt.ann~k.agent-ann1", "prompt.ann~k.agent-ann1~abcde~1", "prompt.ann~k.agent-ann1~abcde~2"}
			others := []string{"prompt.ann.agent-ann1~abcde~1", "prompt.bob~k.agent-ann1~abcde~1", "prompt.-.agent-ann1~abcde~2"}
			for _, s := range slices.Concat(others, own) {
				// PROMPTS acknowledges nothing (no_ack), so a plain publish
				if err := c.nc.Publish(s, []byte(s)); err != nil {
					t.Fatal(err)
				}
			}
			if err := c.nc.Flush(); err != nil {
				t.Fatal(err)
			}
			key := newHost()
			a, err := login(c, key)
			if err != nil {
				t.Fatal(err)
			}
			var got []string
			for _, m := range take(c.listen(a, consumers.PersonDeliver(loginToken(key), "prompts")), time.Second) {
				got = append(got, m.Subject)
			}
			if !slices.Equal(got, own) {
				t.Fatalf("delivered %v, want %v", got, own)
			}
		})
	}
}

// #1380 (RT-6.43): the console's answer to a prompt goes on the answer's subject, which a
// member's reader has in their own agent's home, up to the payload limit of 8 KiB. The login
// service does not read the body.
func TestAMembersReaderPublishesAFullPayloadInTheirAgentsHome(t *testing.T) {
	c, _ := memberLab(t)
	a, err := c.reader(c.memberTok(nil), MemberReadKind, newHost())
	if err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the server's payload limit told to the login", func() bool { return a.nc.MaxPayload() == 8*1024 })
	full := answerBody(8*1024 - len(answerBody(0)))
	if len(full) != 8*1024 || !c.published(t, a, "bus.ans.annown.ann~k", full) {
		t.Fatalf("a body of %d bytes was refused", len(full))
	}
	if err := a.nc.Publish("bus.ans.annown.ann~k", append(full, ' ')); !errors.Is(err, nats.ErrMaxPayload) {
		t.Fatalf("a body over 8 KiB: %v", err)
	}
}

// #1380 (RT-6.43): a host takes an answer's sender from the subject's last token, so no agent
// may publish there, not even one of the home where the person answers: nothing, signed or
// not, is put under the person's anchor by an agent. Whether an "allow" counts is the asking
// host's check, not this service's.
func TestNoAgentPublishesUnderAPersonsAnswerSubject(t *testing.T) {
	c, _ := answerLab(t)
	c.setup() // bob is a member of home
	bob, err := c.login("bob", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	before := c.last("BUS")
	deniedEach(t, bob, []string{"bus.ans.home.ann~k", "bus.ans.home.bob"})
	if after := c.last("BUS"); after != before {
		t.Fatalf("BUS took %d messages from an agent", after-before)
	}
}

// No agent and no person credential may publish or subscribe anywhere under prompt.>; a
// person's subscription on its own deliver subject is the only way to read.
func TestNoAgentOrPersonTouchesThePromptsSubjects(t *testing.T) {
	c, fp := personLab(t)
	fp.see("home")
	key := newHost()
	p, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"prompt.ann.agent-x", "prompt.ann~k.agent-x", "prompt.-.agent-x", "prompt.x",
		"prompt.ann~k.agent-x~abcde~1"} {
		if err := p.nc.Publish(s, []byte("{}")); err != nil {
			t.Fatal(err)
		}
		if !p.denied(t) {
			t.Errorf("a person published %s", s)
		}
	}
	for _, s := range []string{"prompt.>", "prompt.*.*", "prompt.ann.agent-x"} {
		if _, err := p.nc.SubscribeSync(s); err != nil {
			t.Fatal(err)
		}
		if !p.denied(t) {
			t.Errorf("a person subscribed %s", s)
		}
	}
	// an agent
	lab := newConsumerLab(t, nil)
	lab.chat.Channels["alice"] = []string{"home"}
	a, err := lab.login("alice", newHost(), Hello{Home: "home"})
	if err != nil {
		t.Fatal(err)
	}
	for _, s := range []string{"prompt.alice.agent-x", "prompt.alice." + a.name, "prompt.alice." + a.name + "~abcde~1"} {
		if err := a.nc.Publish(s, []byte("{}")); err != nil {
			t.Fatal(err)
		}
		if !a.denied(t) {
			t.Errorf("an agent published %s", s)
		}
	}
	if _, err := a.nc.SubscribeSync("prompt.>"); err != nil {
		t.Fatal(err)
	}
	if !a.denied(t) {
		t.Error("an agent subscribed prompt.>")
	}
}

// The prompts' prefix defaults to prompt and must be a plain token apart from every other prefix.
func TestThePromptsPrefixIsChecked(t *testing.T) {
	ok := Config{Account: "BUS"}.WithDefaults()
	if ok.Subjects.Prompts != consumers.DefaultPromptsPrefix {
		t.Fatalf("prompts default %q", ok.Subjects.Prompts)
	}
	if err := ok.check(); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"bus", "presence", "stats", "req", "goals", "askcards", "trust", DeliverPrefix, inboxPrefix, "a.b", "a*"} {
		c := ok
		c.Subjects.Prompts = bad
		if err := c.check(); err == nil {
			t.Errorf("prompts prefix %q accepted", bad)
		}
	}
}

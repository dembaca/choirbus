package callout

import (
	"strings"
	"testing"

	"github.com/nats-io/nats.go"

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
	for _, s := range []string{"prompt.ann.agent-x", "prompt.ann~k.agent-x", "prompt.-.agent-x", "prompt.x"} {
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
	for _, s := range []string{"prompt.alice.agent-x", "prompt.alice." + a.name} {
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

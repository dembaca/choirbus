package callout

// RT-6.50 step 8: a login sees only homes that are open when its credential is issued. Every
// login reads its homes again after its last consumer write and before its credential is
// encoded. A home closed before that second read is out of the credential and out of the
// consumers the login made (an operator's and a member's login), or refuses the login once its
// consumers of the home are gone (an agent's). A home closed after it is the sweep's, which finds
// the consumers the login made. A second read that fails trims and deletes nothing and refuses.

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go/jetstream"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

// atIssueSteps counts a login's directory reads by name ("Again1" is the first Again)
// and runs a step before or after one of them, or fails it.
type atIssueSteps struct {
	mu     sync.Mutex
	calls  map[string]int
	before map[string]func()
	after  map[string]func()
	fail   string
}

func newSteps() *atIssueSteps {
	return &atIssueSteps{calls: map[string]int{}, before: map[string]func(){}, after: map[string]func(){}}
}

// enter counts the read and runs its before step; the read's key comes back, or the failure.
func (s *atIssueSteps) enter(name string) (string, error) {
	s.mu.Lock()
	s.calls[name]++
	key := fmt.Sprintf("%s%d", name, s.calls[name])
	fn, failing := s.before[key], s.fail == key
	s.mu.Unlock()
	if fn != nil {
		fn()
	}
	if failing {
		return key, errors.New("the directory does not answer")
	}
	return key, nil
}

// leave runs the read's after step.
func (s *atIssueSteps) leave(key string) {
	s.mu.Lock()
	fn := s.after[key]
	s.mu.Unlock()
	if fn != nil {
		fn()
	}
}

func (s *atIssueSteps) count(name string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.calls[name]
}

// atIssuePersons is the directory's Persons with the steps around its reads.
type atIssuePersons struct {
	directory.Persons
	*atIssueSteps
}

// Again is the console login's second read.
func (d atIssuePersons) Again(ctx context.Context, who directory.Who, first directory.LoginHomes) (directory.LoginHomes, error) {
	k, err := d.enter("Again")
	if err != nil {
		return directory.LoginHomes{}, err
	}
	defer d.leave(k)
	return d.Persons.Again(ctx, who, first)
}

// TrustHomes is the first read of the person's own homes (trustRightOf).
func (d atIssuePersons) TrustHomes(ctx context.Context, sub string) ([]string, error) {
	k, err := d.enter("TrustHomes")
	if err != nil {
		return nil, err
	}
	defer d.leave(k)
	return d.Persons.TrustHomes(ctx, sub)
}

// TrustHomesOf is the first read of the trust right's homes with the homes the person owns or
// belongs to (trustRightOf through TrustHomes), counted as TrustHomes is.
func (d atIssuePersons) TrustHomesOf(ctx context.Context, who directory.Who) ([]string, bool, error) {
	k, err := d.enter("TrustHomes")
	if err != nil {
		return nil, false, err
	}
	defer d.leave(k)
	return d.Persons.TrustHomesOf(ctx, who)
}

// atIssueChannels is the directory's Channels with the steps around its membership reads.
type atIssueChannels struct {
	directory.Channels
	*atIssueSteps
}

func (d atIssueChannels) MembershipsOf(ctx context.Context, who directory.Who, chs []string) (map[string]bool, error) {
	k, err := d.enter("MembershipsOf")
	if err != nil {
		return nil, err
	}
	defer d.leave(k)
	return d.Channels.MembershipsOf(ctx, who, chs)
}

// halt closes a home as its owner's halt does: the record first, with its revision.
func halt(t *testing.T, dir *directory.Store, home string) {
	t.Helper()
	c, rev, ok, err := dir.Channel(context.Background(), home)
	if err != nil || !ok {
		t.Errorf("home %s: %v", home, err)
		return
	}
	c.Halt = &directory.Halt{By: c.Owner, At: time.Now(), Why: "closed"}
	if _, err := dir.PutChannel(context.Background(), c, rev); err != nil {
		t.Errorf("halt %s: %v", home, err)
	}
}

// sweep runs the sweep of a closed home, as the admin API starts it after the record.
func (c *cl) sweep(t *testing.T, home string) {
	t.Helper()
	if err := c.mgr.SweepChannel(context.Background(), home); err != nil {
		t.Errorf("sweep %s: %v", home, err)
	}
}

// filters are a consumer's filter subjects; nil when there is none.
func (c *cl) filters(stream, name string) []string {
	ci := c.info(stream, name)
	if ci == nil {
		return nil
	}
	return append(slices.Clone(ci.Config.FilterSubjects), ci.Config.FilterSubject)
}

// namesHome says whether one of the filters is the home's.
func namesHome(filters []string, home string) bool {
	return slices.ContainsFunc(filters, func(f string) bool { return strings.Contains(f, "."+home+".") })
}

// loginFilters are the presence, goals and askcards filters of ann's console login.
func (c *cl) loginFilters(login string) (pres, goals, cards []string) {
	pn, _ := consumers.PersonConsumerNames("person-ann~k", login)
	return c.filters(consumers.PresenceStream, pn), c.filters(consumers.GoalsStream, consumers.PersonGoalsName("person-ann~k", login)),
		c.filters(consumers.AskCardsStream, consumers.PersonAskCardsName("person-ann~k", login))
}

// consoleAtIssueLab is memberLab with the steps around ann's directory reads.
func consoleAtIssueLab(t *testing.T) (*cl, *directory.Store, *atIssueSteps) {
	t.Helper()
	c, dir := memberLab(t)
	steps := newSteps()
	c.svc.SetPersons(c.svc.personHooks().verifier, atIssuePersons{directory.Persons{Store: dir, Log: slogTo(c.logs)}, steps})
	return c, dir, steps
}

// annown is ann's own home: she reads it, its goal records, and answers there (her agent's home).
const annown = "annown"

func TestAnOperatorLoginSeesOnlyHomesOpenAtIssueWhenAHomeClosesBeforeTheSecondRead(t *testing.T) {
	c, dir, steps := consoleAtIssueLab(t)
	steps.before["Again1"] = func() { halt(t, dir, annown) }
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatalf("the login: %v", err)
	}
	if steps.count("Again") != 1 {
		t.Fatalf("%d second reads, want 1", steps.count("Again"))
	}
	pres, goals, cards := c.loginFilters(loginToken(key))
	for what, f := range map[string][]string{"presence": pres, "goals": goals, "askcards": cards} {
		if namesHome(f, annown) || !namesHome(f, "memberhome") {
			t.Errorf("the %s consumer: %v, want memberhome and not %s", what, f, annown)
		}
	}
	if c.published(t, a, AnswerSubject("bus", annown, "ann~k"), answerBody(0)) {
		t.Error("the credential answers in a home closed before it was issued")
	}
	if !c.published(t, a, AnswerSubject("bus", "bobhome", "ann~k"), answerBody(0)) {
		t.Error("the credential lost the answer right in an open home")
	}
}

func TestAnOperatorLoginSeesOnlyHomesOpenAtIssueWhenAHomeClosesAfterTheSecondRead(t *testing.T) {
	c, dir, steps := consoleAtIssueLab(t)
	steps.after["Again1"] = func() { halt(t, dir, annown); c.sweep(t, annown) }
	key := newHost()
	if _, err := c.operator(c.consoleToken("ann", nil), key); err != nil {
		t.Fatalf("the login: %v", err)
	}
	if steps.count("Again") != 1 {
		t.Fatalf("%d second reads, want 1", steps.count("Again"))
	}
	_, goals, cards := c.loginFilters(loginToken(key))
	for what, f := range map[string][]string{"goals": goals, "askcards": cards} {
		if namesHome(f, annown) || !namesHome(f, "memberhome") {
			t.Errorf("after the sweep the %s consumer: %v, want memberhome and not %s", what, f, annown)
		}
	}
}

// A member's sphere holds the agents of its homes (agent-x1 is memberhome's): a home of the sphere
// no longer open at the second read leaves the login's consumers and refuses the login, and the
// next login reads the sphere without that home and its agents.
func TestAMemberLoginSeesOnlyHomesOpenAtIssueWhenAHomeClosesBeforeTheSecondRead(t *testing.T) {
	c, dir, steps := consoleAtIssueLab(t)
	steps.before["Again1"] = func() { halt(t, dir, "memberhome") }
	key := newHost()
	if _, err := c.reader(c.memberTok(nil), MemberReadKind, key); err == nil || !strings.Contains(c.logs.String(), ErrHomeClosed.Error()) {
		t.Fatalf("the login: %v, want it refused for a home of its sphere no longer open:\n%s", err, c.logs.String())
	}
	if steps.count("Again") != 1 {
		t.Fatalf("%d second reads, want 1", steps.count("Again"))
	}
	pres, goals, cards := c.loginFilters(loginToken(key))
	for what, f := range map[string][]string{"presence": pres, "goals": goals, "askcards": cards} {
		if namesHome(f, "memberhome") || !namesHome(f, annown) {
			t.Errorf("the %s consumer: %v, want %s and not memberhome", what, f, annown)
		}
	}
	a, err := c.reader(c.memberTok(nil), MemberReadKind, key)
	if err != nil {
		t.Fatalf("the next login: %v", err)
	}
	pres, _, _ = c.loginFilters(loginToken(key))
	if namesHome(pres, "memberhome") || slices.ContainsFunc(pres, func(f string) bool { return strings.Contains(f, "agent-x1") }) ||
		!slices.ContainsFunc(pres, func(f string) bool { return strings.Contains(f, "agent-ann1") }) {
		t.Errorf("the next login's presence consumer: %v, want agent-ann1 and neither memberhome nor its agent-x1", pres)
	}
	if !c.published(t, a, AnswerSubject("bus", annown, "ann~k"), answerBody(0)) {
		t.Error("the next login lost the answer right in an open home")
	}
}

func TestAMemberLoginSeesOnlyHomesOpenAtIssueWhenAHomeClosesAfterTheSecondRead(t *testing.T) {
	c, dir, steps := consoleAtIssueLab(t)
	steps.after["Again1"] = func() { halt(t, dir, annown); c.sweep(t, annown) }
	key := newHost()
	a, err := c.reader(c.memberTok(nil), MemberReadKind, key)
	if err != nil {
		t.Fatalf("the login: %v", err)
	}
	if steps.count("Again") != 1 {
		t.Fatalf("%d second reads, want 1", steps.count("Again"))
	}
	_, goals, cards := c.loginFilters(loginToken(key))
	for what, f := range map[string][]string{"goals": goals, "askcards": cards} {
		if namesHome(f, annown) || !namesHome(f, "memberhome") {
			t.Errorf("after the sweep the %s consumer: %v, want memberhome and not %s", what, f, annown)
		}
	}
	// the home was open at issue: the credential carries its answer right until it ends
	if !c.published(t, a, AnswerSubject("bus", annown, "ann~k"), answerBody(0)) {
		t.Error("the credential has no answer right in a home open at issue")
	}
}

// edit changes a home's record as an administrator's update does, with its revision.
func edit(t *testing.T, dir *directory.Store, home string, change func(*directory.Channel)) {
	t.Helper()
	c, rev, ok, err := dir.Channel(context.Background(), home)
	if err != nil || !ok {
		t.Errorf("home %s: %v", home, err)
		return
	}
	change(&c)
	if _, err := dir.PutChannel(context.Background(), c, rev); err != nil {
		t.Errorf("update %s: %v", home, err)
	}
}

// A home the person was removed from between the reads counts as a closed one.
func TestAnOperatorLoginSeesOnlyHomesOpenAtIssueWhenThePersonLeavesAHomeBeforeTheSecondRead(t *testing.T) {
	c, dir, steps := consoleAtIssueLab(t)
	steps.before["Again1"] = func() {
		edit(t, dir, "memberhome", func(ch *directory.Channel) { ch.Members = []string{"sub-x"} })
	}
	key := newHost()
	if _, err := c.operator(c.consoleToken("ann", nil), key); err != nil {
		t.Fatalf("the login: %v", err)
	}
	pres, goals, cards := c.loginFilters(loginToken(key))
	for what, f := range map[string][]string{"presence": pres, "goals": goals, "askcards": cards} {
		if namesHome(f, "memberhome") || !namesHome(f, annown) {
			t.Errorf("the %s consumer: %v, want %s and not memberhome", what, f, annown)
		}
	}
}

// Every home of the first read closes before the second: the login's consumers name none of
// them, those that read nothing else are gone, and the credential answers nowhere.
func TestAnOperatorLoginSeesOnlyHomesOpenAtIssueWhenAllItsHomesCloseBeforeTheSecondRead(t *testing.T) {
	c, dir, steps := consoleAtIssueLab(t)
	// bob's agent's guest channel, which ann sees by its trust, gets a record: a home without one
	// stays where the first read kept it without one
	if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: "guestx", Owner: "sub-bob", Members: []string{"sub-bob"}}, 0); err != nil {
		t.Fatal(err)
	}
	homes := []string{"open", annown, "memberhome", "pubmember", "bobhome", "guestg", "foreignhome", "guestx"}
	steps.before["Again1"] = func() {
		for _, h := range homes {
			halt(t, dir, h)
		}
	}
	key := newHost()
	a, err := c.operator(c.consoleToken("ann", nil), key)
	if err != nil {
		t.Fatalf("the login: %v", err)
	}
	pres, goals, cards := c.loginFilters(loginToken(key))
	for _, h := range homes {
		if namesHome(pres, h) {
			t.Errorf("the presence consumer names %s: %v", h, pres)
		}
	}
	if goals != nil || cards != nil {
		t.Errorf("the goals and askcards consumers stand: %v %v", goals, cards)
	}
	for _, h := range []string{annown, "bobhome"} {
		if c.published(t, a, AnswerSubject("bus", h, "ann~k"), answerBody(0)) {
			t.Errorf("the credential answers in %s, closed before it was issued", h)
		}
	}
}

// A second read that fails is no closed home: nothing is trimmed, the login is refused as the
// first read's failure refuses it, and the next login is issued.
func TestAConsoleLoginWhoseSecondReadFailsTrimsNothingAndIsRefused(t *testing.T) {
	for _, tc := range []struct {
		kind, fail string
		login      func(c *cl, key nkeys.KeyPair) error
	}{
		{"operator", "Again1", func(c *cl, key nkeys.KeyPair) error {
			_, err := c.operator(c.consoleToken("ann", nil), key)
			return err
		}},
		{"member", "Again1", func(c *cl, key nkeys.KeyPair) error {
			_, err := c.reader(c.memberTok(nil), MemberReadKind, key)
			return err
		}},
	} {
		t.Run(tc.kind, func(t *testing.T) {
			c, dir, steps := consoleAtIssueLab(t)
			key := newHost()
			if err := tc.login(c, key); err != nil {
				t.Fatalf("the first login: %v", err)
			}
			pres, goals, cards := c.loginFilters(loginToken(key))
			steps.mu.Lock()
			steps.calls = map[string]int{}
			steps.fail = tc.fail
			// a home closes, and the read that would see it fails
			steps.before[tc.fail] = func() { halt(t, dir, "memberhome") }
			steps.mu.Unlock()
			err := tc.login(c, key)
			if err == nil {
				t.Fatal("a login whose second read failed was issued")
			}
			p2, g2, k2 := c.loginFilters(loginToken(key))
			if !slices.Equal(p2, pres) || !slices.Equal(g2, goals) || !slices.Equal(k2, cards) {
				t.Fatalf("the consumers changed after a failed second read:\n%v %v %v\nwant\n%v %v %v", p2, g2, k2, pres, goals, cards)
			}
			if !strings.Contains(c.logs.String(), "the directory does not answer") {
				t.Errorf("the refusal does not name the failed read:\n%s", c.logs.String())
			}
			steps.mu.Lock()
			steps.fail = ""
			steps.mu.Unlock()
			if err := tc.login(c, key); err != nil {
				t.Fatalf("the next login: %v", err)
			}
		})
	}
}

// agentAtIssueLab is a consumer lab whose agent alice (sub-alice) belongs to home and guest1 in
// the real directory, with the steps around the membership reads; before, when set, runs at
// alice's reconcile after her channel consumers are made.
func agentAtIssueLab(t *testing.T) (*cl, *directory.Store, *atIssueSteps, *func()) {
	t.Helper()
	var before func()
	var mu sync.Mutex
	c := newConsumerLab(t, func(cfg *consumers.Config) {
		cfg.BeforeRecord = func(string) error {
			mu.Lock()
			fn := before
			before = nil
			mu.Unlock()
			if fn != nil {
				fn()
			}
			return nil
		}
	})
	js, err := jetstream.New(c.nc)
	if err != nil {
		t.Fatal(err)
	}
	dir, err := directory.Open(ctx5(t), js, "", false)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := dir.Login(ctx5(t), "sub-alice", "alice", "alice"); err != nil {
		t.Fatal(err)
	}
	for _, ch := range []string{"home", "guest1"} {
		if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: ch, Owner: "sub-alice", Members: []string{"sub-alice"}}, 0); err != nil {
			t.Fatal(err)
		}
	}
	if err := dir.MarkImported(ctx5(t), time.Now()); err != nil {
		t.Fatal(err)
	}
	c.svc.SetAnchors(directory.Anchors{Store: dir})
	steps := newSteps()
	c.svc.channels = atIssueChannels{directory.Channels{Store: dir}, steps}
	return c, dir, steps, &before
}

var aliceHello = Hello{Home: "home", Guests: []string{"guest1"}}

// homeConsumers are the agent's consumers that read home: its channel and people consumers and
// its goals and trust consumers when their filters name it.
func (c *cl) homeConsumers(agent, home string) []string {
	var out []string
	for _, n := range []struct{ stream, name string }{{"BUS", agent + "_ch_" + home}, {"BUS", agent + "_hu_" + home},
		{consumers.GoalsStream, agent + "_goals"}, {consumers.TrustStream, agent + "_trust"}} {
		if namesHome(c.filters(n.stream, n.name), home) {
			out = append(out, n.stream+"/"+n.name)
		}
	}
	return out
}

func TestAnAgentLoginSeesOnlyHomesOpenAtIssueWhenAHomeClosesBeforeTheSecondRead(t *testing.T) {
	c, dir, steps, before := agentAtIssueLab(t)
	*before = func() { halt(t, dir, "home") }
	host := newHost()
	if _, err := c.login("alice", host, aliceHello); err == nil || !strings.Contains(c.logs.String(), ErrHomeClosed.Error()) {
		t.Fatalf("the login: %v, want it refused for a home no longer open:\n%s", err, c.logs.String())
	}
	if steps.count("MembershipsOf") != 2 {
		t.Fatalf("%d membership reads, want 2", steps.count("MembershipsOf"))
	}
	pub, _ := host.PublicKey()
	agent := DefaultNamePrefix + name("alice", pub, "")
	if left := c.homeConsumers(agent, "home"); len(left) > 0 {
		t.Fatalf("consumers of the closed home stand: %v", left)
	}
	if c.info("BUS", agent+"_ch_guest1") == nil {
		t.Fatal("the consumer of the open guest channel is gone")
	}
	// the host's next login is granted the open channel alone
	a, err := c.login("alice", host, aliceHello)
	if err != nil {
		t.Fatalf("the next login: %v", err)
	}
	publishes(t, a, map[string]bool{"bus.ch.guest1." + agent: false, "bus.ch.home." + agent: true})
}

func TestAnAgentLoginSeesOnlyHomesOpenAtIssueWhenAHomeClosesAfterTheSecondRead(t *testing.T) {
	c, dir, steps, _ := agentAtIssueLab(t)
	steps.after["MembershipsOf2"] = func() { halt(t, dir, "home"); c.sweep(t, "home") }
	host := newHost()
	if _, err := c.login("alice", host, aliceHello); err != nil {
		t.Fatalf("the login: %v", err)
	}
	pub, _ := host.PublicKey()
	agent := DefaultNamePrefix + name("alice", pub, "")
	if left := c.homeConsumers(agent, "home"); len(left) > 0 {
		t.Fatalf("after the sweep consumers of the closed home stand: %v", left)
	}
	if c.info("BUS", agent+"_ch_guest1") == nil {
		t.Fatal("the sweep took the open guest channel's consumer")
	}
}

func TestAnAgentLoginWhoseSecondReadFailsDeletesNothingAndIsRefused(t *testing.T) {
	c, _, steps, _ := agentAtIssueLab(t)
	steps.fail = "MembershipsOf2"
	host := newHost()
	if _, err := c.login("alice", host, aliceHello); err == nil || !strings.Contains(c.logs.String(), "directory lookup failed") ||
		strings.Contains(c.logs.String(), ErrHomeClosed.Error()) {
		t.Fatalf("the login: %v, want it refused as a directory failure:\n%s", err, c.logs.String())
	}
	pub, _ := host.PublicKey()
	agent := DefaultNamePrefix + name("alice", pub, "")
	if got := c.homeConsumers(agent, "home"); len(got) < 2 {
		t.Fatalf("consumers deleted after a failed second read: %v left", got)
	}
	steps.mu.Lock()
	steps.fail = ""
	steps.mu.Unlock()
	if _, err := c.login("alice", host, aliceHello); err != nil {
		t.Fatalf("the next login: %v", err)
	}
}

// senderAtIssueLab is trustLab with two homes of ann's own agents that have a record, annhome and
// annhome2, and the steps around ann's directory reads.
func senderAtIssueLab(t *testing.T) (*cl, *directory.Store, *atIssueSteps) {
	t.Helper()
	c, dir := trustLab(t)
	exp := time.Now().Add(Lifetime).Unix()
	if err := dir.PutAgentTrust(ctx5(t), directory.AgentTrust{Agent: "agent-ann2", Owner: "ann.k",
		Channels: []string{"annhome2"}, Home: "annhome2", Exp: exp}); err != nil {
		t.Fatal(err)
	}
	for _, home := range []string{"annhome", "annhome2"} {
		if _, err := dir.PutChannel(ctx5(t), directory.Channel{Name: home, Owner: "sub-ann", Members: []string{"sub-ann"}}, 0); err != nil {
			t.Fatal(err)
		}
	}
	steps := newSteps()
	c.svc.SetPersons(c.svc.personHooks().verifier, atIssuePersons{directory.Persons{Store: dir, Log: slogTo(c.logs)}, steps})
	return c, dir, steps
}

// The send-only credential (RT-6.52) reads the homes of its trust right again after it has written
// the person's directory entry: a home closed after the first read is not in the credential, and
// with none left the login is refused as one without a right to send. ann's trust right holds the
// homes of her agents (annhome, annhome2) and the homes she belongs to (memberhome, pubmember).
func TestASendOnlyLoginSeesOnlyHomesOpenAtIssue(t *testing.T) {
	t.Run("one home closes", func(t *testing.T) {
		c, dir, steps := senderAtIssueLab(t)
		steps.after["TrustHomes1"] = func() { halt(t, dir, "annhome") }
		uc := c.personClaimsAt(t, newHost(), c.sendTok("ann", nil), time.Now())
		if steps.count("TrustHomes") != 1 {
			t.Fatalf("%d first reads of the trust homes, want 1", steps.count("TrustHomes"))
		}
		want := []string{"trust.annhome2.ann~k", "trust.memberhome.ann~k", "trust.pubmember.ann~k"}
		if got := uc.Permissions.Pub.Allow; !slices.Equal(got, want) {
			t.Errorf("publish %v, want the open homes' trust subjects %v", got, want)
		}
	})
	t.Run("all homes close", func(t *testing.T) {
		c, dir, steps := senderAtIssueLab(t)
		steps.after["TrustHomes1"] = func() {
			for _, h := range []string{"annhome", "annhome2", "memberhome", "pubmember"} {
				halt(t, dir, h)
			}
		}
		if _, err := c.operator(c.sendTok("ann", nil), newHost()); err == nil ||
			!strings.Contains(c.logs.String(), ErrNotOperator.Error()) {
			t.Fatalf("the login: %v, want it refused as one without a right to send:\n%s", err, c.logs.String())
		}
	})
	t.Run("the second read fails", func(t *testing.T) {
		c, _, steps := senderAtIssueLab(t)
		steps.fail = "Again1"
		if _, err := c.operator(c.sendTok("ann", nil), newHost()); err == nil ||
			!strings.Contains(c.logs.String(), "the directory does not answer") {
			t.Fatalf("the login: %v, want it refused for the failed read:\n%s", err, c.logs.String())
		}
	})
}

// RT-6.50 step 8, RT-6.70 step 2: the role wish follows the second read too. ann owns annown, where
// her agent-ann1 runs: a credential issued after annown closed carries no wish there, one issued
// while it is open carries both.
func TestAnOperatorLoginWishesOnlyInHomesOpenAtIssue(t *testing.T) {
	for _, closes := range []bool{false, true} {
		c, dir, steps := consoleAtIssueLab(t)
		if closes {
			steps.before["Again1"] = func() { halt(t, dir, annown) }
		}
		a, err := c.operator(c.consoleToken("ann", nil), newHost())
		if err != nil {
			t.Fatalf("closes=%v: the login: %v", closes, err)
		}
		for _, role := range wishRoles {
			if got := c.publishedPresence(t, a, WishSubject("presence", annown, "agent-ann1", role, "ann~k")); got == closes {
				t.Errorf("closes=%v: the %s wish in %s published=%v", closes, role, annown, got)
			}
		}
	}
}

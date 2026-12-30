package callout

import (
	"errors"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// The console's read of a home's posts (#796, ADR-015's amendment of 2026-12-11): the manager
// makes, per read, one short-lived consumer on BUS, checked against the login's own record,
// deleted before the login's next read and after ReadLife, its filters the home's two
// subjects and never a direct message's.

// readLab is a consumer lab that collects the deletions the manager schedules (Config's
// AfterFunc hook), so a test runs them when it wants.
func readLab(t *testing.T) (*cl, chan time.Duration, chan func()) {
	t.Helper()
	later := make(chan time.Duration, 8)
	run := make(chan func(), 8)
	c := newConsumerLab(t, func(cfg *consumers.Config) {
		cfg.AfterFunc = func(d time.Duration, f func()) { later <- d; run <- f }
	})
	return c, later, run
}

// readLogin is a person's login with its own record live on PRESENCE, as the callout writes
// it at each issue: the person's name and an end in the future.
func (c *cl) readLogin(t *testing.T, person string, exp time.Time) (nkeys.KeyPair, string) {
	t.Helper()
	key := newHost()
	login := loginToken(key)
	c.putRecord(t, login, person, exp)
	return key, login
}

// putRecord writes the login's own record, or replaces it.
func (c *cl) putRecord(t *testing.T, login, person string, exp time.Time) {
	t.Helper()
	body := `{"v":1,"name":"` + person + `","anchor":"hu~x.k","iat":` +
		strconv.FormatInt(time.Now().Unix(), 10) + `,"exp":` + strconv.FormatInt(exp.Unix(), 10) + `}`
	if err := c.nc.Publish(consumers.PersonRecordSubject("presence", login), []byte(body)); err != nil {
		t.Fatal(err)
	}
	c.flush(t)
}

func (c *cl) flush(t *testing.T) {
	t.Helper()
	if err := c.nc.Flush(); err != nil {
		t.Fatal(err)
	}
}

const readPerson = "person-ann~k"

// TestAReadOfAThreadMakesTheLoginsOneShortLivedConsumer: a thread read makes the consumer
// with the amendment's every bound — the home's two subjects only, from the root's sequence,
// no acks, rate-limited, in memory, the person and the login in its metadata for the brake's
// sweep — answers the token to listen on, the messages pending and the stream's own ends,
// delivers the home's posts and nothing of another home or a direct message, and deletes the
// consumer after ReadLife.
func TestAReadOfAThreadMakesTheLoginsOneShortLivedConsumer(t *testing.T) {
	c, later, run := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	posts := []uint64{}
	for i := 0; i < 3; i++ {
		posts = append(posts, c.publish("bus.ch.dev.agent-a", `{"v":1}`))
	}
	root := posts[0]
	c.publish("bus.ch.other.agent-b", `{"v":1}`) // another home's post: not the read's
	want := consumers.ReadWant{Kind: consumers.ReadThread, Home: "dev", Root: root}
	made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login,
		consumers.Identity{Anchor: "hu~x.k", Sub: "sub-ann"}, want)
	if err != nil {
		t.Fatalf("the read was refused: %v", err)
	}
	if len(made.Read) != 16 || !readTokenOK(made.Read) {
		t.Fatalf("the read's token: %q", made.Read)
	}
	if made.Deliver != "deliver.person."+login+".thread."+made.Read || made.First != 1 ||
		made.Pending != 3 || made.Last != c.last("BUS") {
		t.Fatalf("the read's answer: %+v", made)
	}
	ci := c.info("BUS", consumers.PersonReadName(readPerson, login))
	if ci == nil {
		t.Fatal("no read consumer")
	}
	if ci.Config.DeliverSubject != made.Deliver || ci.Config.AckPolicy != nats.AckNonePolicy ||
		ci.Config.DeliverPolicy != nats.DeliverByStartSequencePolicy || ci.Config.OptStartSeq != root ||
		!strings.EqualFold(strings.Join(ci.Config.FilterSubjects, ","), "bus.ch.dev.*,bus.hu.dev.*") ||
		ci.Config.InactiveThreshold != consumers.ReadInactiveThreshold || ci.Config.RateLimit != consumers.ReadRateBits ||
		!ci.Config.MemoryStorage {
		t.Fatalf("the read consumer: %+v", ci.Config)
	}
	if md := ci.Config.Metadata; md["person"] != readPerson || md["person_login"] != login || md["channels"] != "dev" ||
		md["anchor"] != "hu~x.k" || md["sub"] != "sub-ann" {
		t.Fatalf("the read consumer's metadata: %v", md)
	}
	// the deliveries reach the login's subject alone: the home's posts from the root,
	// no other home's, no direct message
	got := c.listenAdmin(t, made.Deliver)
	c.publish("bus.ch.dev.agent-a", `{"v":1,"more":true}`)
	c.publish("bus.ch.other.agent-b", `{"v":1}`)
	c.publish("bus.hu.dev.hu~y~k", `{"v":1}`)
	c.publish("bus.dm.agent-a.hu~y~k", `{"v":1}`)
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
	for _, s := range []string{"bus.ch.dev.agent-a", "bus.hu.dev.hu~y~k"} {
		if !seen[s] {
			t.Errorf("%s not delivered", s)
		}
	}
	for _, s := range []string{"bus.ch.other.agent-b", "bus.dm.agent-a.hu~y~k"} {
		if seen[s] {
			t.Errorf("%s delivered", s)
		}
	}
	// the service deletes the consumer after ReadLife
	select {
	case d := <-later:
		if d != consumers.ReadLife {
			t.Fatalf("the deletion's delay: %v", d)
		}
	default:
		t.Fatal("no deletion scheduled")
	}
	(<-run)()
	waitFor(t, "the read consumer gone", func() bool { return c.info("BUS", consumers.PersonReadName(readPerson, login)) == nil })
}

// TestOneReadALoginWhateverCameOfTheLast: the login's next read replaces its last consumer
// — one a login, deleted before the new one is made — and no two reads share a token, so
// their deliveries never mix.
func TestOneReadALoginWhateverCameOfTheLast(t *testing.T) {
	c, _, _ := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	root := c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	want := consumers.ReadWant{Kind: consumers.ReadThread, Home: "dev", Root: root}
	first, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, consumers.Identity{Sub: "sub-ann"}, want)
	if err != nil {
		t.Fatalf("the first read: %v", err)
	}
	second, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, consumers.Identity{Sub: "sub-ann"}, want)
	if err != nil {
		t.Fatalf("the second read: %v", err)
	}
	if first.Read == second.Read {
		t.Fatalf("two reads share a token: %q", first.Read)
	}
	if c.info("BUS", consumers.PersonReadName(readPerson, login)) == nil {
		t.Fatal("the read consumer is gone")
	}
	if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil || ci.Config.DeliverSubject != second.Deliver {
		t.Fatalf("the second read's consumer: %+v", ci.Config)
	}
}

// TestAReadNeedsALiveLoginOfThatPerson: no record, one that ran out and one of another
// person's names are no live login of the person's, so no consumer is made for them; a
// person's or home's form the store refuses is no read either.
func TestAReadNeedsALiveLoginOfThatPerson(t *testing.T) {
	c, _, _ := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	root := c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	want := consumers.ReadWant{Kind: consumers.ReadThread, Home: "dev", Root: root}
	identity := consumers.Identity{Sub: "sub-ann"}
	made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, want)
	if err != nil {
		t.Fatalf("a live login: %v", err)
	}
	// a login without a record
	other := loginToken(newHost())
	if _, err := c.mgr.EnsureRead(ctx5(t), readPerson, other, identity, want); !errors.Is(err, consumers.ErrNoLogin) {
		t.Fatalf("a login without a record: %v", err)
	}
	// a record that ran out
	c.putRecord(t, login, readPerson, time.Now().Add(-time.Minute))
	if _, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, want); !errors.Is(err, consumers.ErrNoLogin) {
		t.Fatalf("a login that ran out: %v", err)
	}
	// another person's record under this login's name
	c.putRecord(t, login, "person-mal~k", time.Now().Add(15*time.Minute))
	if _, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, want); !errors.Is(err, consumers.ErrNoLogin) {
		t.Fatalf("another person's login: %v", err)
	}
	// the forms the store refuses
	for _, bad := range []consumers.ReadWant{
		{Kind: consumers.ReadThread, Home: "dev"},
		{Kind: consumers.ReadThread, Home: "Bad Home", Root: root},
		{Kind: consumers.ReadLatest, Home: "dev", Agent: "bad agent"},
		{Kind: consumers.ReadIds, Home: "dev", Ids: []uint64{root, 0}},
		{Kind: "other", Home: "dev"},
	} {
		if _, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, bad); !errors.Is(err, consumers.ErrBadRead) {
			t.Fatalf("a bad read %+v: %v", bad, err)
		}
	}
	// the valid read's consumer still stands, unchanged: a refused read made none
	if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil ||
		ci.Config.DeliverSubject != made.Deliver {
		t.Fatalf("a refused read replaced the consumer: %+v", ci.Config)
	}
}

// TestTheLatestReadStartsWhereItIsTold: an agent's latest posts start where the console
// names — the read before last had fewer than the gap, so it starts at the stream's first —
// and the single posts behind ids start at their smallest sequence.
func TestTheLatestReadStartsWhereItIsTold(t *testing.T) {
	c, _, _ := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	identity := consumers.Identity{Sub: "sub-ann"}
	// fewer messages than the gap: the default start is the stream's first
	first := c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	second := c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity,
		consumers.ReadWant{Kind: consumers.ReadLatest, Home: "dev", Agent: "agent-a"})
	if err != nil {
		t.Fatalf("the latest read: %v", err)
	}
	if made.Pending != 2 || made.First != first || made.Last != second {
		t.Fatalf("the latest read's answer: %+v", made)
	}
	if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil ||
		ci.Config.OptStartSeq != made.First || !strings.EqualFold(strings.Join(ci.Config.FilterSubjects, ","), "bus.ch.dev.agent-a") {
		t.Fatalf("the latest read's consumer: %+v", ci.Config)
	}
	// a named start: the read extends backwards from there
	made, err = c.mgr.EnsureRead(ctx5(t), readPerson, login, identity,
		consumers.ReadWant{Kind: consumers.ReadLatest, Home: "dev", Agent: "agent-a", Start: second})
	if err != nil || made.Pending != 1 {
		t.Fatalf("a read from a named start: %+v %v", made, err)
	}
	// single posts behind ids: the smallest id's sequence
	made, err = c.mgr.EnsureRead(ctx5(t), readPerson, login, identity,
		consumers.ReadWant{Kind: consumers.ReadIds, Home: "dev", Ids: []uint64{second, first}})
	if err != nil || made.Pending != 2 {
		t.Fatalf("the ids read: %+v %v", made, err)
	}
	if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil || ci.Config.OptStartSeq != first ||
		!strings.EqualFold(strings.Join(ci.Config.FilterSubjects, ","), "bus.ch.dev.*,bus.hu.dev.*") {
		t.Fatalf("the ids read's consumer: %+v", ci.Config)
	}
}

// readTokenOK: sixteen of [a-z0-9].
func readTokenOK(read string) bool {
	if len(read) != 16 {
		return false
	}
	for _, r := range read {
		if !('a' <= r && r <= 'f' || '0' <= r && r <= '9') {
			return false
		}
	}
	return true
}

// listenAdmin subscribes on the lab's own connection, which may read anything: the
// deliveries of a read reach the login's subject, which the console's credential reads.
func (c *cl) listenAdmin(t *testing.T, subject string) chan *nats.Msg {
	t.Helper()
	ch := make(chan *nats.Msg, 256)
	sub, err := c.nc.ChanSubscribe(subject, ch)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = sub.Unsubscribe() })
	return ch
}

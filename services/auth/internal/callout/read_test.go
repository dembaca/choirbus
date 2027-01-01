package callout

import (
	"errors"
	"net"
	"strconv"
	"strings"
	"sync"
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
	// the streams take no acks, and a flush says only that the server took the record: wait
	// until PRESENCE holds it before the read asks for it
	subject := consumers.PersonRecordSubject("presence", login)
	before := c.last(consumers.PresenceStream)
	if err := c.nc.Publish(subject, []byte(body)); err != nil {
		t.Fatal(err)
	}
	c.flush(t)
	deadline := time.Now().Add(5 * time.Second)
	for {
		m, err := c.js.GetLastMsg(consumers.PresenceStream, subject)
		if err == nil && m.Sequence > before {
			return
		}
		if err != nil && !errors.Is(err, nats.ErrMsgNotFound) {
			t.Fatal(err)
		}
		if time.Now().After(deadline) {
			t.Fatal("the login's record never reached PRESENCE")
		}
		time.Sleep(5 * time.Millisecond)
	}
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
		{Kind: consumers.ReadLatest, Home: "dev", Agent: "agent-a", Start: 5}, // start is a thread's cursor
		{Kind: consumers.ReadIds, Home: "dev", Ids: []uint64{root, 0}},
		{Kind: consumers.ReadIds, Home: "dev", Ids: []uint64{root}, Start: 5},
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

// TestTheLatestReadSearchesForTheAgentsLatestPosts: the service finds where an agent's
// latest posts start — one read, however silent the agent — widening its gap fourfold
// until the sixty the console asks for are waiting or the stream's beginning is reached,
// halving it when more than four hundred wait, at most ReadLatestTries consumers one at
// a time, each with a token of its own; the answer names no cursor, for the search was
// the service's own.
func TestTheLatestReadSearchesForTheAgentsLatestPosts(t *testing.T) {
	identity := consumers.Identity{Sub: "sub-ann"}
	latest := func() consumers.ReadWant {
		return consumers.ReadWant{Kind: consumers.ReadLatest, Home: "dev", Agent: "agent-a"}
	}
	// twelve posts: the default gap already holds them, one attempt
	t.Run("the default gap holds them", func(t *testing.T) {
		c, _, _ := readLab(t)
		_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
		first := c.publishN("bus.ch.dev.agent-a", 12)
		made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, latest())
		if err != nil {
			t.Fatalf("the latest read: %v", err)
		}
		if made.Pending != 12 || made.First != 0 || made.Last != 0 {
			t.Fatalf("the latest read's answer: %+v", made)
		}
		if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil ||
			ci.Config.OptStartSeq != first || ci.Config.DeliverSubject != made.Deliver ||
			!strings.EqualFold(strings.Join(ci.Config.FilterSubjects, ","), "bus.ch.dev.agent-a") {
			t.Fatalf("the latest read's consumer: %+v", ci.Config)
		}
	})
	// a busy agent: more than ReadLatestMost wait within the gap, so the search halves
	// its gap back until the window holds no more than four hundred
	t.Run("a busy agent narrows the gap", func(t *testing.T) {
		c, _, _ := readLab(t)
		_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
		c.publishN("bus.ch.dev.agent-a", 700)
		made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, latest())
		if err != nil {
			t.Fatalf("the busy latest read: %v", err)
		}
		if made.Pending != 250 {
			t.Fatalf("the busy latest read's answer: %+v", made)
		}
		if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil ||
			ci.Config.OptStartSeq != c.last("BUS")-249 || ci.Config.DeliverSubject != made.Deliver {
			t.Fatalf("the busy latest read's consumer: %+v", ci.Config)
		}
	})
	// a silent agent: its posts lie before the gap, so the search widens fourfold until
	// the beginning is reached; an agent with no post at all ends there too
	t.Run("a silent agent widens back", func(t *testing.T) {
		c, _, _ := readLab(t)
		_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
		c.publishN("bus.ch.dev.agent-a", 3)
		c.publishN("bus.ch.dev.agent-b", 3000)
		made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, latest())
		if err != nil {
			t.Fatalf("the silent latest read: %v", err)
		}
		if made.Pending != 3 {
			t.Fatalf("the silent latest read's answer: %+v", made)
		}
		if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil ||
			ci.Config.OptStartSeq != 1 || ci.Config.DeliverSubject != made.Deliver {
			t.Fatalf("the silent latest read's consumer: %+v", ci.Config)
		}
		made, err = c.mgr.EnsureRead(ctx5(t), readPerson, login, identity,
			consumers.ReadWant{Kind: consumers.ReadLatest, Home: "dev", Agent: "agent-none"})
		if err != nil || made.Pending != 0 {
			t.Fatalf("the agent without a post: %+v %v", made, err)
		}
	})
	// an agent that posted much and fell silent: its posts lie far before the gap, past
	// thousands of another's — the search widens fourfold until its window reaches the
	// stream's beginning and finds more waiting than the bound allows, then halves between
	// the widest gap that held too few and the narrowest that held too many, and the
	// smallest window that holds at least ReadLatestWant wins: the posts it delivers end
	// at the stream's end, so their last ten are the agent's true ten latest, the older
	// ones before them cut away
	t.Run("a once-busy agent wins the smallest window", func(t *testing.T) {
		c, _, _ := readLab(t)
		_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
		c.publishN("bus.ch.dev.agent-a", 600)
		c.publishN("bus.ch.dev.agent-b", 50000)
		made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, identity, latest())
		if err != nil {
			t.Fatalf("the once-busy latest read: %v", err)
		}
		// the twelfth window is the smallest that holds at least ReadLatestWant: it
		// begins inside the stream, past the agent's first posts, and the three hundred
		// and seventy-five of its messages that wait are under the bound
		if made.Pending != 375 || made.First != 0 || made.Last != 0 || made.Beginning {
			t.Fatalf("the once-busy latest read's answer: %+v", made)
		}
		if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil ||
			ci.Config.OptStartSeq != 226 || ci.Config.DeliverSubject != made.Deliver ||
			!strings.EqualFold(strings.Join(ci.Config.FilterSubjects, ","), "bus.ch.dev.agent-a") {
			t.Fatalf("the once-busy latest read's consumer: %+v", ci.Config)
		}
	})
}

// publishN stores n posts on the subject and answers the sequence of the first of them.
func (c *cl) publishN(subject string, n int) uint64 {
	c.t.Helper()
	before := c.last("BUS")
	for i := 0; i < n; i++ {
		if err := c.nc.Publish(subject, []byte(`{"v":1}`)); err != nil {
			c.t.Fatal(err)
		}
	}
	_ = c.nc.Flush()
	deadline := time.Now().Add(5 * time.Second)
	for c.last("BUS") < before+uint64(n) && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	return before + 1
}

// TestTheOldReadsTimerEndsOnlyItsOwnConsumer: the deletion after ReadLife takes the
// person's lock and deletes only the consumer that is still its read's own — the login's
// next read reuses the name with a deliver subject of its own, and the old timer must not
// end the next one's read.
func TestTheOldReadsTimerEndsOnlyItsOwnConsumer(t *testing.T) {
	c, _, run := readLab(t)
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
	// the first read's timer fires after the second read: the second's consumer stands
	(<-run)()
	if ci := c.info("BUS", consumers.PersonReadName(readPerson, login)); ci == nil ||
		ci.Config.DeliverSubject != second.Deliver {
		t.Fatalf("the old timer ended the next read's consumer: %+v", ci.Config)
	}
	// its own timer ends it
	(<-run)()
	waitFor(t, "the read consumer gone", func() bool { return c.info("BUS", consumers.PersonReadName(readPerson, login)) == nil })
}

// TestAThreadReadStartsAtItsCursorNeverBeforeTheRoot: `start` is the thread read's cursor,
// the sequence it delivers from — never before the root, 0 the root itself.
func TestAThreadReadStartsAtItsCursorNeverBeforeTheRoot(t *testing.T) {
	c, _, _ := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	root := c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	name := consumers.PersonReadName(readPerson, login)
	for _, start := range []uint64{0, root - 1, root, root + 1} {
		made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, consumers.Identity{Sub: "sub-ann"},
			consumers.ReadWant{Kind: consumers.ReadThread, Home: "dev", Root: root, Start: start})
		if err != nil {
			t.Fatalf("start %d: %v", start, err)
		}
		if ci := c.info("BUS", name); ci == nil || ci.Config.OptStartSeq != max(start, root) {
			t.Fatalf("start %d: the consumer %+v", start, ci.Config)
		}
		if made.First != 1 || made.Last != c.last("BUS") {
			t.Fatalf("start %d: the answer %+v", start, made)
		}
	}
}

// TestParsePostIdTakesOnlyTheBusForm: a post id is the bus's own `n1:<home>:<seq>` — a form
// without the prefix, a bad home, a zero or a non-number is no id of any post.
func TestParsePostIdTakesOnlyTheBusForm(t *testing.T) {
	for _, tc := range []struct {
		id   string
		home string
		seq  uint64
		ok   bool
	}{
		{"n1:dev:3", "dev", 3, true},
		{"dev:3", "", 0, false},     // no bus prefix
		{"mm:abc123", "", 0, false}, // a Mattermost id
		{"n1:dev", "", 0, false},
		{"n1:dev:0", "", 0, false},
		{"n1:dev:x", "", 0, false},
		{"n1:dev:3:4", "", 0, false},
		{"n1:Bad Home:3", "", 0, false},
		{"n1::3", "", 0, false},
		{"", "", 0, false},
	} {
		home, seq, ok := consumers.ParsePostId(tc.id)
		if home != tc.home || seq != tc.seq || ok != tc.ok {
			t.Errorf("%q: got (%q, %d, %v), want (%q, %d, %v)", tc.id, home, seq, ok, tc.home, tc.seq, tc.ok)
		}
	}
}

// TestAnIdsReadReadsTheHomesTwoSubjectsAlone: an ids read makes the consumer of the
// home's two subjects only — never a direct message's — starting at the smallest id's
// sequence, and ends by its inactivity after 30 s should its deletion go missing.
func TestAnIdsReadReadsTheHomesTwoSubjectsAlone(t *testing.T) {
	c, _, _ := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	dev := c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	c.publish("bus.dm.agent-a.hu~y~k", `{"v":1}`) // a direct message: no filter names it
	c.publish("bus.ch.other.agent-b", `{"v":1}`)  // another home's post
	made, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, consumers.Identity{Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadIds, Home: "dev", Ids: []uint64{dev}})
	if err != nil {
		t.Fatalf("the ids read: %v", err)
	}
	if made.Pending != 1 {
		t.Fatalf("the ids read's answer: %+v", made)
	}
	ci := c.info("BUS", consumers.PersonReadName(readPerson, login))
	if ci == nil || !strings.EqualFold(strings.Join(ci.Config.FilterSubjects, ","), "bus.ch.dev.*,bus.hu.dev.*") ||
		ci.Config.OptStartSeq != dev || ci.Config.DeliverSubject != made.Deliver ||
		ci.Config.InactiveThreshold != 30*time.Second {
		t.Fatalf("the ids read's consumer: %+v", ci.Config)
	}
	// a direct message and another home's post reach no subscription of the login
	got := c.listenAdmin(t, made.Deliver)
	c.publish("bus.dm.agent-a.hu~y~k", `{"v":1,"more":true}`)
	c.publish("bus.ch.other.agent-b", `{"v":1,"more":true}`)
	for quiet := time.After(2 * time.Second); ; {
		select {
		case m := <-got:
			if m.Subject != "bus.ch.dev.agent-a" {
				t.Errorf("%s delivered", m.Subject)
			}
			continue
		case <-quiet:
		}
		break
	}
}

// TestAnIdsReadTakesAtMostSixteenIds: sixteen ids are one read, seventeen are refused.
func TestAnIdsReadTakesAtMostSixteenIds(t *testing.T) {
	c, _, _ := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	root := c.publish("bus.ch.dev.agent-a", `{"v":1}`)
	sixteen := make([]uint64, 16)
	for i := range sixteen {
		sixteen[i] = root
	}
	if _, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, consumers.Identity{Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadIds, Home: "dev", Ids: sixteen}); err != nil {
		t.Fatalf("sixteen ids: %v", err)
	}
	if _, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, consumers.Identity{Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadIds, Home: "dev", Ids: append(sixteen, root)}); !errors.Is(err, consumers.ErrBadRead) {
		t.Fatalf("seventeen ids: %v", err)
	}
}

// TestTheLatestReadsConsumerIsDeletedAfterReadLife: the search ends like the thread read
// does — its consumer is deleted after ten seconds, the length of a page's read.
func TestTheLatestReadsConsumerIsDeletedAfterReadLife(t *testing.T) {
	c, later, run := readLab(t)
	_, login := c.readLogin(t, readPerson, time.Now().Add(15*time.Minute))
	c.publishN("bus.ch.dev.agent-a", 12)
	if _, err := c.mgr.EnsureRead(ctx5(t), readPerson, login, consumers.Identity{Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadLatest, Home: "dev", Agent: "agent-a"}); err != nil {
		t.Fatalf("the latest read: %v", err)
	}
	select {
	case d := <-later:
		if d != 10*time.Second {
			t.Fatalf("the deletion's delay: %v", d)
		}
	default:
		t.Fatal("no deletion scheduled")
	}
	(<-run)()
	waitFor(t, "the read consumer gone", func() bool {
		return c.info("BUS", consumers.PersonReadName(readPerson, login)) == nil
	})
}

// TestAPersonsEleventhSubscriptionIsRefused: the credential's subscription bound is ten —
// an operator's nine at the worst (the seven consumers' deliver subjects, the trust
// consumer's #1595 among them, the request answers' wildcard and the one thread read's
// own; the reads run one at a time, the reader's lock) and a member's eight, the tenth a
// spare. The test holds all ten to pin the bound, so an eleventh is the server's to
// refuse: the login reads what the console shows and nothing wider.
func TestAPersonsEleventhSubscriptionIsRefused(t *testing.T) {
	c, _ := personLab(t)
	key := newHost()
	pub, _ := key.PublicKey()
	login := loginToken(key)
	errs := make(chan error, 16)
	nc, err := nats.Connect(c.url, nats.Nkey(pub, key.Sign), nats.Token(c.consoleToken("ann", nil)),
		nats.Timeout(operatorWait), nats.MaxReconnects(0),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, e error) { errs <- e }))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	root := c.publish("bus.ch.home.agent-x", `{"v":1}`)
	made, err := c.mgr.EnsureRead(ctx5(t), "person-ann~k", login,
		consumers.Identity{Anchor: "ann.k", Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadThread, Home: "home", Root: root})
	if err != nil {
		t.Fatalf("the read: %v", err)
	}
	// a second read's deliver, in the spare slot's place, makes the tenth subscription
	second := c.publish("bus.ch.home.agent-x", `{"v":1,"page":2}`)
	turned, err := c.mgr.EnsureRead(ctx5(t), "person-ann~k", login,
		consumers.Identity{Anchor: "ann.k", Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadThread, Home: "home", Root: second})
	if err != nil {
		t.Fatalf("the page's turn: %v", err)
	}
	got := make(chan *nats.Msg, 256)
	for _, s := range []string{
		"deliver.person." + login + ".presence",
		"deliver.person." + login + ".stats",
		"deliver.person." + login + ".notices",
		"deliver.person." + login + ".goals",
		"deliver.person." + login + ".askcards",
		"deliver.person." + login + ".prompts",
		"deliver.person." + login + ".trust",
		made.Deliver,
		turned.Deliver,
		"deliver.person." + login + ".req.>",
	} {
		if _, err := nc.ChanSubscribe(s, got); err != nil {
			t.Fatalf("subscribe %s: %v", s, err)
		}
	}
	// the eleventh goes past the credential's bound of ten
	if _, err := nc.ChanSubscribe("deliver.person."+login+".thread."+turned.Read, got); err != nil {
		t.Fatal(err)
	}
	_ = nc.Flush()
	select {
	case e := <-errs:
		if !strings.Contains(strings.ToLower(e.Error()), "subscription") {
			t.Fatalf("the eleventh subscription: %v", e)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the eleventh subscription was taken")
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

// dialerToCut is a dialer the test can cut: it keeps the latest socket, so the client loses
// the connection and reconnects through it again.
type dialerToCut struct {
	mu   sync.Mutex
	conn net.Conn
}

func (d *dialerToCut) Dial(network, address string) (net.Conn, error) {
	conn, err := net.Dial(network, address)
	if err != nil {
		return nil, err
	}
	d.mu.Lock()
	d.conn = conn
	d.mu.Unlock()
	return conn, nil
}

func (d *dialerToCut) cut() {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.conn != nil {
		_ = d.conn.Close()
	}
}

// TestAPersonsSubscriptionsFitTheConsolesConsumersThroughAReconnect: the console's server
// holds, per login, nine subscriptions at once at the worst — the seven consumers' deliver
// subjects (the trust consumer's, #1595, among them), the answers of its requests and the
// one thread read's own — this test holds all ten, the credential's bound, with a second
// read's deliver in the spare's place, so a reconnect takes the same ten again (the
// credential's limit is maxPersonSubs; #796 review).
func TestAPersonsSubscriptionsFitTheConsolesConsumersThroughAReconnect(t *testing.T) {
	c, _ := personLab(t)
	key := newHost()
	pub, _ := key.PublicKey()
	login := loginToken(key)
	d := &dialerToCut{}
	errs := make(chan error, 16)
	nc, err := nats.Connect(c.url, nats.Nkey(pub, key.Sign), nats.Token(c.consoleToken("ann", nil)),
		nats.Timeout(operatorWait), nats.ReconnectWait(50*time.Millisecond), nats.MaxReconnects(10),
		nats.SetCustomDialer(d),
		nats.ErrorHandler(func(_ *nats.Conn, _ *nats.Subscription, e error) { errs <- e }))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	// a thread read of the person's own home, as the console's server makes one
	root := c.publish("bus.ch.home.agent-x", `{"v":1}`)
	made, err := c.mgr.EnsureRead(ctx5(t), "person-ann~k", login,
		consumers.Identity{Anchor: "ann.k", Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadThread, Home: "home", Root: root})
	if err != nil {
		t.Fatalf("the read: %v", err)
	}
	// a second read's deliver, in the spare slot's place, makes the tenth subscription
	second := c.publish("bus.ch.home.agent-x", `{"v":1,"page":2}`)
	turned, err := c.mgr.EnsureRead(ctx5(t), "person-ann~k", login,
		consumers.Identity{Anchor: "ann.k", Sub: "sub-ann"},
		consumers.ReadWant{Kind: consumers.ReadThread, Home: "home", Root: second})
	if err != nil {
		t.Fatalf("the page's turn: %v", err)
	}
	// ten subscriptions: the nine a login needs at the worst, and the spare held too
	got := make(chan *nats.Msg, 256)
	for _, s := range []string{
		"deliver.person." + login + ".presence",
		"deliver.person." + login + ".stats",
		"deliver.person." + login + ".notices",
		"deliver.person." + login + ".goals",
		"deliver.person." + login + ".askcards",
		"deliver.person." + login + ".prompts",
		"deliver.person." + login + ".trust",
		made.Deliver,
		turned.Deliver,
		"deliver.person." + login + ".req.>",
	} {
		if _, err := nc.ChanSubscribe(s, got); err != nil {
			t.Fatalf("subscribe %s: %v", s, err)
		}
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	readOf := func(subject string) bool { // a delivery keeps the post's own subject
		for {
			select {
			case m := <-got:
				if m.Subject == subject {
					return true
				}
			case <-time.After(2 * time.Second):
				return false
			}
		}
	}
	// the read's delivery and a request's answer reach the login
	c.publish("bus.ch.home.agent-x", `{"v":1,"more":true}`)
	if !readOf("bus.ch.home.agent-x") {
		t.Fatal("the read's delivery did not reach the login")
	}
	if err := c.nc.Publish("deliver.person."+login+".req.abc", []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	c.flush(t)
	if !readOf("deliver.person." + login + ".req.abc") {
		t.Fatal("a request's answer did not reach the login")
	}
	// the connection is cut and comes back: the same ten subscriptions again
	d.cut()
	waitFor(t, "the connection lost", func() bool { return nc.Status() == nats.RECONNECTING })
	waitFor(t, "the connection back", func() bool { return nc.Status() == nats.CONNECTED })
	c.publish("bus.ch.home.agent-x", `{"v":1,"page":2}`)
	if !readOf("bus.ch.home.agent-x") {
		t.Fatal("the read's delivery did not survive the reconnect")
	}
	// no subscription hit the credential's limit
	for {
		select {
		case e := <-errs:
			if strings.Contains(strings.ToLower(e.Error()), "subscription") {
				t.Fatalf("the ten subscriptions: %v", e)
			}
		default:
			return
		}
	}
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

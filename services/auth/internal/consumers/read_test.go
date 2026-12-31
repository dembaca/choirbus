package consumers

import (
	"context"
	"errors"
	"log/slog"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// The read's ends (#796): a read's consumer is deleted by a timer in this process alone,
// so the manager sweeps what outlives it — at its start, with every look at the brake,
// and when the home was halted or retired, which finds the latest read's consumer by its
// metadata. The sweep is the lost timer's backstop, not a second end beside it: it takes
// a consumer only when it is still the one it saw and past its read's life.

// aClock is the manager's clock under test: it stands at the real now and moves only
// when the test moves it, so a consumer made now is as old as the test says, without a
// wait for the real one.
type aClock struct {
	mu  sync.Mutex
	now time.Time
}

func (c *aClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

// Move moves the clock, and with it every consumer's age.
func (c *aClock) Move(d time.Duration) {
	c.mu.Lock()
	c.now = c.now.Add(d)
	c.mu.Unlock()
}

// readTimers records the read consumers' deletion timers instead of running them,
// as a process restarted within a read's life never does; the test runs them (drop).
type readTimers struct {
	mu   sync.Mutex
	funs []func()
}

func (t *readTimers) after(_ time.Duration, f func()) {
	t.mu.Lock()
	t.funs = append(t.funs, f)
	t.mu.Unlock()
}

// drop runs the recorded timers once and answers how many there were.
func (t *readTimers) drop() int {
	t.mu.Lock()
	funs := t.funs
	t.funs = nil
	t.mu.Unlock()
	for _, f := range funs {
		f()
	}
	return len(funs)
}

// readClockManager is a manager on an embedded server whose read timers never fire but
// are recorded, whose clock the test moves and whose brake looks as often as it says.
func readClockManager(t *testing.T, brake time.Duration) (*nats.Conn, *Manager, *aClock, *readTimers) {
	t.Helper()
	clock := &aClock{now: time.Now()}
	timers := &readTimers{}
	nc := embedded(t)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler),
		BrakeInterval: brake, Now: clock.Now, AfterFunc: timers.after})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	t.Cleanup(cancel)
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
	return nc, m, clock, timers
}

// readManager is readClockManager at the tests' usual brake interval.
func readManager(t *testing.T) (*nats.Conn, *Manager) {
	nc, m, _, _ := readClockManager(t, 50*time.Millisecond)
	return nc, m
}

// readLogin writes the login's own record on PRESENCE, as the callout does at each issue,
// and answers the login's name.
func readLogin(t *testing.T, nc *nats.Conn, person string) string {
	t.Helper()
	login := "u" + strings.Repeat("a", 55)
	body := `{"v":1,"name":"` + person + `","anchor":"ann.k","iat":` +
		strconv.FormatInt(time.Now().Unix(), 10) + `,"exp":` +
		strconv.FormatInt(time.Now().Add(15*time.Minute).Unix(), 10) + `}`
	js, err := nc.JetStream()
	if err != nil {
		t.Fatal(err)
	}
	subject := PersonRecordSubject("presence", login)
	storedAfter(t, js, PresenceStream, subject, func() {
		if err := nc.Publish(subject, []byte(body)); err != nil {
			t.Fatal(err)
		}
	})
	return login
}

// storedAfter publishes with publish and waits until the stream holds a message on the subject
// past the stream's last one before, and answers that message's number: its own, also when
// another message reaches the stream meanwhile. The streams take no acks ("no_ack"), and a
// flush says only that the server took a message: the stream stores it a moment later.
func storedAfter(t *testing.T, js nats.JetStreamContext, stream, subject string, publish func()) uint64 {
	t.Helper()
	si, err := js.StreamInfo(stream)
	if err != nil {
		t.Fatal(err)
	}
	before := si.State.LastSeq
	publish()
	deadline := time.Now().Add(5 * time.Second)
	for {
		m, err := js.GetLastMsg(stream, subject)
		if err == nil && m.Sequence > before {
			return m.Sequence
		}
		if err != nil && !errors.Is(err, nats.ErrMsgNotFound) {
			t.Fatal(err)
		}
		if time.Now().After(deadline) {
			t.Fatalf("the message on %s never reached %s", subject, stream)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// readOf makes the login's one read consumer of the home it names, with a post to read.
func readOf(t *testing.T, nc *nats.Conn, m *Manager, person, login, home, kind, agent string) string {
	t.Helper()
	subject := "bus.ch." + home + "." + agent
	root := storedAfter(t, m.js, BusStream, subject, func() {
		if err := nc.Publish(subject, []byte(`{"v":1}`)); err != nil {
			t.Fatal(err)
		}
	})
	want := ReadWant{Kind: kind, Home: home, Agent: agent}
	if kind == ReadThread {
		want.Root = root
	}
	if _, err := m.EnsureRead(ctx20(t), person, login, Identity{Anchor: "ann.k", Sub: "sub-ann"},
		want); err != nil {
		t.Fatalf("the read: %v", err)
	}
	return PersonReadName(person, login)
}

// ctx20 is a context of twenty seconds, the tests' own bound.
func ctx20(t *testing.T) context.Context {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	t.Cleanup(cancel)
	return ctx
}

// noBrake is a brake that holds nobody.
type noBrake struct{}

func (noBrake) Holds(string, string) string { return "" }

// TestTheManagerSweepsTheReadsItsLostTimerLeft: the deletion after ReadLife runs in this
// process alone, so a consumer whose timer went missing — a restart within the ten
// seconds, a failed delete — ends by the manager's own sweep once it is past its read's
// life on the server's clock, and an agent's consumer of the same home stays.
func TestTheManagerSweepsTheReadsItsLostTimerLeft(t *testing.T) {
	nc, m, _, _ := readClockManager(t, 50*time.Millisecond)
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	if err := m.Reconcile(ctx20(t), "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	waitAged(t)
	if err := m.SweepReads(ctx20(t)); err != nil {
		t.Fatalf("the sweep: %v", err)
	}
	if !gone(t, m, BusStream, name) {
		t.Fatal("the read's consumer outlived its lost timer")
	}
	if gone(t, m, BusStream, "agent-a_ch_dev") {
		t.Fatal("the sweep took an agent's consumer")
	}
}

// TestTheSweepLeavesAReadThatStillRuns: the sweep is the lost timer's backstop, not a
// second end beside it: a read still within its life keeps its consumer — the page
// reads on it.
func TestTheSweepLeavesAReadThatStillRuns(t *testing.T) {
	nc, m, _, _ := readClockManager(t, 50*time.Millisecond)
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	if err := m.SweepReads(ctx20(t)); err != nil {
		t.Fatalf("the sweep: %v", err)
	}
	if gone(t, m, BusStream, name) {
		t.Fatal("the sweep ended a read still within its life")
	}
}

// TestTheSweepsAgeIsTheServersNotTheManagers: the sweep's age is one clock, the
// server's — both ends of it come from the same answer it reads the consumer again
// with — so this process's clock has no say in it: shifted far past the read's life,
// the sweep still leaves a read the server sees young.
func TestTheSweepsAgeIsTheServersNotTheManagers(t *testing.T) {
	nc, m, clock, _ := readClockManager(t, 50*time.Millisecond)
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	clock.Move(ReadLife + readSweepGrace + time.Minute)
	if err := m.SweepReads(ctx20(t)); err != nil {
		t.Fatalf("the sweep: %v", err)
	}
	if gone(t, m, BusStream, name) {
		t.Fatal("the sweep aged a read by this process's clock, not the server's")
	}
}

// TestWatchBrakeSweepsTheReadsAtItsStartAndWithEveryLook: the reads' sweep runs at
// the brake's start and with every look after it — each time only what is past its
// read's life on the server's clock: a young read stands the looks, one past its life
// goes with one.
func TestWatchBrakeSweepsTheReadsAtItsStartAndWithEveryLook(t *testing.T) {
	nc, m, _, _ := readClockManager(t, 50*time.Millisecond)
	if err := m.Reconcile(ctx20(t), "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	m.WatchBrake(ctx, noBrake{})
	// young, it stands the brake's looks
	stillStands(t, m, name, time.Second, "a read within its life did not stand the brake's looks")
	// once it is past its life, a look at the brake takes it
	waitAged(t)
	waitForGone(t, m, name, "the reads' sweep did not run with a look at the brake")
	if gone(t, m, BusStream, "agent-a_ch_dev") {
		t.Fatal("the sweep took an agent's consumer")
	}
}

// TestWatchBrakeSweepsTheReadsAtTheManagerStart: the reads' cleanup runs at the manager's
// start, before the brake's first look — a restart within a read's life is the case it is
// for — so a brake that looks long after leaves nothing standing either. The interval
// here is an hour, so the start alone can take the leftover, aged on the server's clock.
func TestWatchBrakeSweepsTheReadsAtTheManagerStart(t *testing.T) {
	nc, m, _, _ := readClockManager(t, time.Hour)
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	waitAged(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	m.WatchBrake(ctx, noBrake{})
	waitForGone(t, m, name, "the reads' cleanup did not run at the manager's start")
}

// failingDeletes is a JetStream context whose first consumer delete fails, as a store
// that will not answer once: the search's next try meets it and must end halfway.
type failingDeletes struct {
	nats.JetStreamContext
	misses int
}

func (f *failingDeletes) DeleteConsumer(stream, name string, opts ...nats.JSOpt) error {
	if f.misses > 0 {
		f.misses--
		return errors.New("the store did not answer")
	}
	return f.JetStreamContext.DeleteConsumer(stream, name, opts...)
}

// TestASearchThatEndsHalfwayDeletesItsLastTry: a search for an agent's latest posts that
// fails on a consumer of its own — here the store will not delete the try before its
// next — schedules the consumer of the try it last made like one that ends well: the
// half-done search leaves no consumer to the inactivity alone.
func TestASearchThatEndsHalfwayDeletesItsLastTry(t *testing.T) {
	nc, m, _, timers := readClockManager(t, 50*time.Millisecond)
	login := readLogin(t, nc, "person-ann")
	// more posts than one window may hold, so the search must narrow after its first try
	for i := 0; i < ReadLatestMost+1; i++ {
		if err := nc.Publish("bus.ch.dev.agent-a", []byte(`{"v":1}`)); err != nil {
			t.Fatal(err)
		}
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	// JetStream takes the messages in only after the flush; wait for them, so
	// the search's first window really holds too many
	waitPosted(t, m, uint64(ReadLatestMost+1))
	m.js = &failingDeletes{JetStreamContext: m.js, misses: 1}
	if _, err := m.EnsureRead(ctx20(t), "person-ann", login, Identity{Anchor: "ann.k", Sub: "sub-ann"},
		ReadWant{Kind: ReadLatest, Home: "dev", Agent: "agent-a"}); err == nil {
		t.Fatal("the search did not fail halfway")
	}
	if n := timers.drop(); n == 0 {
		t.Fatal("the half-done search scheduled no deletion")
	}
	if !gone(t, m, BusStream, PersonReadName("person-ann", login)) {
		t.Fatal("the half-done search left its last try's consumer")
	}
}

// TestTheLatestSearchWidensPastAWindowOfReactions: reactions run over the agent's own
// subject too, and the console drops them only after the read — a window of twenty
// reactions and two posts at the end of a long silence is not the ten the console shows.
// The search must widen past it until its window asks for ReadLatestWant again, and its
// answer says the window began at the stream's own first message, so nothing older exists.
func TestTheLatestSearchWidensPastAWindowOfReactions(t *testing.T) {
	nc, m, _, _ := readClockManager(t, time.Hour)
	login := readLogin(t, nc, "person-ann")
	post := func(n int, subject string) {
		for i := 0; i < n; i++ {
			if err := nc.Publish(subject, []byte(`{"v":1}`)); err != nil {
				t.Fatal(err)
			}
		}
	}
	// the agent's older posts, a long stretch of another sender's messages, and at the
	// end twenty reactions beside two posts: the first window holds only them
	post(200, "bus.ch.dev.agent-a")
	post(3000, "bus.hu.dev.hu-ann")
	post(20, "bus.ch.dev.agent-a")
	post(2, "bus.ch.dev.agent-a")
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	waitPosted(t, m, 3222)
	made, err := m.EnsureRead(ctx20(t), "person-ann", login, Identity{Anchor: "ann.k", Sub: "sub-ann"},
		ReadWant{Kind: ReadLatest, Home: "dev", Agent: "agent-a"})
	if err != nil {
		t.Fatalf("the search: %v", err)
	}
	if made.Pending < ReadLatestWant {
		t.Fatalf("the search stopped at the reactions' window: %d pending", made.Pending)
	}
	if !made.Beginning {
		t.Fatal("the widened window does not begin at the stream's first message")
	}
}

// TestTheLatestSearchAnswersABeginningItNeverReached: a pile of reactions alone at the
// stream's end — every window that asks for the wanted count holds nothing else — answers
// Beginning false: the page says its list may be missing older posts instead of "no posts".
func TestTheLatestSearchAnswersABeginningItNeverReached(t *testing.T) {
	nc, m, _, _ := readClockManager(t, time.Hour)
	login := readLogin(t, nc, "person-ann")
	post := func(n int, subject string) {
		for i := 0; i < n; i++ {
			if err := nc.Publish(subject, []byte(`{"v":1}`)); err != nil {
				t.Fatal(err)
			}
		}
	}
	// the agent's posts far back, then a long silence, then two thousand reactions alone
	post(200, "bus.ch.dev.agent-a")
	post(1000, "bus.hu.dev.hu-ann")
	post(2000, "bus.ch.dev.agent-a")
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	waitPosted(t, m, 3200)
	made, err := m.EnsureRead(ctx20(t), "person-ann", login, Identity{Anchor: "ann.k", Sub: "sub-ann"},
		ReadWant{Kind: ReadLatest, Home: "dev", Agent: "agent-a"})
	if err != nil {
		t.Fatalf("the search: %v", err)
	}
	if made.Beginning {
		t.Fatal("a window of reactions alone says it began at the stream's first message")
	}
}

// waitPosted waits until the BUS stream holds as many messages as were
// published: a flush says the server took them, JetStream stores them only a
// moment later.
func waitPosted(t *testing.T, m *Manager, last uint64) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		st, err := m.busState(ctx20(t))
		if err != nil {
			t.Fatal(err)
		}
		if st.Last >= last {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("the posts never reached the stream: %d of %d", st.Last, last)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// TestTheSweepDeletesTheConsumerItSawNotTheNextReadOfTheName: the sweep takes the
// person's lock and reads the consumer again before it deletes it — the login's next
// read re-makes the same name, with a deliver subject of its own and, when it reads
// another home, that home in its metadata — and what the sweep saw, the old read,
// must never end the new one: the reads' own sweep knows it by the deliver subject,
// a closed home's by the home in its metadata, and the closed home's own read, read
// again now, is the one that goes.
func TestTheSweepDeletesTheConsumerItSawNotTheNextReadOfTheName(t *testing.T) {
	nc, m, _, _ := readClockManager(t, 50*time.Millisecond)
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	saw, err := m.info(ctx20(t), BusStream, name)
	if err != nil || saw == nil {
		t.Fatalf("the read's consumer: %v", err)
	}
	// the login's next read, of another home: the same name, its own deliver subject
	// and its own home in its metadata
	readOf(t, nc, m, "person-ann", login, "other", ReadThread, "agent-a")
	if gone, err := m.dropReadSwept(ctx20(t), &saw.ConsumerInfo, true, ""); err != nil || gone {
		t.Fatalf("the reads' sweep took the next read of the name: gone %v, err %v", gone, err)
	}
	if gone, err := m.dropReadSwept(ctx20(t), &saw.ConsumerInfo, false, "dev"); err != nil || gone {
		t.Fatalf("the closed home's sweep took the next read of the name: gone %v, err %v", gone, err)
	}
	if gone(t, m, BusStream, name) {
		t.Fatal("the sweep ended the next read of the name")
	}
	// the read of the closed home itself, read again now, is the one that goes
	readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	fresh, err := m.info(ctx20(t), BusStream, name)
	if err != nil || fresh == nil {
		t.Fatalf("the closed home's read: %v", err)
	}
	if gone, err := m.dropReadSwept(ctx20(t), &fresh.ConsumerInfo, false, "dev"); err != nil || !gone {
		t.Fatalf("the closed home's sweep left its own read: gone %v, err %v", gone, err)
	}
	if !gone(t, m, BusStream, name) {
		t.Fatal("the closed home's read still stands")
	}
}

// waitAged waits until a consumer made now is past its read's life on the server's
// own clock: the sweep's age is the server's, so the test waits the real time —
// ReadLife, the sweep's grace and a moment more.
func waitAged(t *testing.T) {
	t.Helper()
	time.Sleep(ReadLife + readSweepGrace + 250*time.Millisecond)
}

// stillStands waits the while and says the consumer stood, the reason if it fell.
func stillStands(t *testing.T, m *Manager, name string, while time.Duration, reason string) {
	t.Helper()
	time.Sleep(while)
	if gone(t, m, BusStream, name) {
		t.Fatal(reason)
	}
}

// waitForGone waits for the consumer to be gone, the reason if it never is.
func waitForGone(t *testing.T, m *Manager, name, reason string) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !gone(t, m, BusStream, name) && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if !gone(t, m, BusStream, name) {
		t.Fatal(reason)
	}
}

// TestSweepChannelEndsAReadOfTheAgentLatestPosts: a halted or retired home ends a read of
// its posts also when the search made the read's consumer — its filter names the home
// alone (`ch.<home>.<agent>`), which no whole-token match finds, so the sweep takes it by
// its metadata; another home's latest read stays. It ends at once, however young the
// read: the home's halt ended the membership the read stood on.
func TestSweepChannelEndsAReadOfTheAgentLatestPosts(t *testing.T) {
	nc, m := readManager(t)
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadLatest, "agent-a")
	// another login's read of another home's agent: not the closed home's
	other := readLogin(t, nc, "person-bob")
	stays := readOf(t, nc, m, "person-bob", other, "other", ReadLatest, "agent-b")
	if err := m.SweepChannel(ctx20(t), "dev"); err != nil {
		t.Fatalf("the sweep: %v", err)
	}
	if !gone(t, m, BusStream, name) {
		t.Fatal("the closed home's latest read still stands")
	}
	if gone(t, m, BusStream, stays) {
		t.Fatal("the sweep ended another home's read")
	}
}

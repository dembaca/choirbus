package consumers

import (
	"context"
	"log/slog"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go"
)

// The read's ends (#796): a read's consumer is deleted by a timer in this process alone,
// so the manager sweeps what outlives it — at its start, with every look at the brake,
// and when the home was halted or retired, which finds the latest read's consumer by its
// metadata.

// readManager is a manager on an embedded server whose read timers never fire, as one
// whose process was restarted within the read's life, and whose brake looks often.
func readManager(t *testing.T) (*nats.Conn, *Manager) {
	t.Helper()
	nc := embedded(t)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: slog.New(slog.DiscardHandler),
		BrakeInterval: 50 * time.Millisecond, AfterFunc: func(time.Duration, func()) {}})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	t.Cleanup(cancel)
	if err := m.EnsureStreams(ctx); err != nil {
		t.Fatal(err)
	}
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
	if err := nc.Publish(PersonRecordSubject("presence", login), []byte(body)); err != nil {
		t.Fatal(err)
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	return login
}

// readOf makes the login's one read consumer of the home it names, with a post to read.
func readOf(t *testing.T, nc *nats.Conn, m *Manager, person, login, home, kind, agent string) string {
	t.Helper()
	if err := nc.Publish("bus.ch."+home+"."+agent, []byte(`{"v":1}`)); err != nil {
		t.Fatal(err)
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	want := ReadWant{Kind: kind, Home: home, Agent: agent}
	if kind == ReadThread {
		si, err := m.js.StreamInfo(BusStream)
		if err != nil {
			t.Fatal(err)
		}
		want.Root = si.State.LastSeq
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
// seconds, a failed delete — ends by the manager's own sweep, and an agent's consumer of
// the same home stays.
func TestTheManagerSweepsTheReadsItsLostTimerLeft(t *testing.T) {
	nc, m := readManager(t)
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	if err := m.Reconcile(ctx20(t), "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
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

// TestWatchBrakeSweepsTheReadsAtItsStartAndWithEveryLook: the reads' sweep runs at the
// manager's start, not only once the brake's interval passed, and with every look at the
// brake after it.
func TestWatchBrakeSweepsTheReadsAtItsStartAndWithEveryLook(t *testing.T) {
	nc, m := readManager(t)
	if err := m.Reconcile(ctx20(t), "agent-a", "alice", "alice", []string{"dev"}, "dev", nil); err != nil {
		t.Fatal(err)
	}
	login := readLogin(t, nc, "person-ann")
	name := readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	m.WatchBrake(ctx, noBrake{})
	// the leftover goes at the manager's start
	waitForGone(t, m, name, "the reads' sweep did not run at the manager's start")
	// one that comes later goes with a look at the brake
	readOf(t, nc, m, "person-ann", login, "dev", ReadThread, "agent-a")
	waitForGone(t, m, name, "the reads' sweep did not run with a look at the brake")
	if gone(t, m, BusStream, "agent-a_ch_dev") {
		t.Fatal("the sweep took an agent's consumer")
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
// its metadata; another home's latest read stays.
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

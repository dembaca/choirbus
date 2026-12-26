package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	goflag "flag"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
)

// updateStatusRecords rewrites the console's fixture of the bridge's status record from the
// code, the one way it changes; without it the committed file is the contract the console's
// reader is tested against (RT-6.66).
var updateStatusRecords = goflag.Bool("update-status-records", false, "rewrite tests/vectors/status-records/bridge.json")

// logBuffer is a log buffer two goroutines may use.
type logBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *logBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *logBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

// statusLab is a writer with a clock, a probe state and a publisher the test moves.
type statusLab struct {
	w      *statusWriter
	h      *health
	now    time.Time
	oldest time.Time
	mmDown bool // the connection to Mattermost is down
	fail   error
	mu     sync.Mutex
	got    [][]byte
	logs   *logBuffer
}

func newStatusLab() *statusLab {
	l := &statusLab{h: &health{}, now: time.Unix(1800000000, 0), logs: &logBuffer{}}
	l.w = &statusWriter{started: l.now.Add(-2 * time.Hour), now: func() time.Time { return l.now }, health: l.h,
		mattermost: func() bool { return !l.mmDown },
		oldest:     func() (time.Time, bool) { return l.oldest, !l.oldest.IsZero() },
		publish: func(subject string, body []byte) error {
			l.mu.Lock()
			defer l.mu.Unlock()
			if subject != "presence.service.bridge.v1" {
				return fmt.Errorf("subject %q", subject)
			}
			l.got = append(l.got, body)
			return l.fail
		},
		log: slog.New(slog.NewTextHandler(l.logs, nil))}
	return l
}

func (l *statusLab) published() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return len(l.got)
}

// last is the last record published.
func (l *statusLab) last(t *testing.T) statusRecord {
	t.Helper()
	l.mu.Lock()
	defer l.mu.Unlock()
	var r statusRecord
	if len(l.got) == 0 {
		t.Fatal("nothing published")
	}
	if err := json.Unmarshal(l.got[len(l.got)-1], &r); err != nil {
		t.Fatal(err)
	}
	return r
}

// RT-6.66: what the bridge writes is the console's fixture, byte for byte: the fields in their
// order, a reason always set, and nothing that names a home, an agent, a person or a host.
func TestTheBridgesStatusRecordIsTheConsolesFixture(t *testing.T) {
	l := newStatusLab()
	l.h.stuckOn(true)
	l.oldest = l.now.Add(-125 * time.Second)
	l.w.tick(true)
	body := l.got[0]
	if len(body) > 512 { // PRESENCE takes 4 KiB a message
		t.Fatalf("the record has %d bytes", len(body))
	}
	var fields map[string]any
	if err := json.Unmarshal(body, &fields); err != nil {
		t.Fatal(err)
	}
	keys := make([]string, 0, len(fields))
	for k := range fields {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	if want := "every homes_stuck iat oldest_undelivered_sec reason service since started state v"; strings.Join(keys, " ") != want {
		t.Fatalf("fields %v; want %s", keys, want)
	}
	dir := filepath.Join("..", "..", "..", "..", "tests", "vectors", "status-records")
	path := filepath.Join(dir, "bridge.json")
	if *updateStatusRecords {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, append(bytes.Clone(body), '\n'), 0o644); err != nil {
			t.Fatal(err)
		}
		return
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("%s: %v (rerun with -update-status-records)", path, err)
	}
	if w := strings.TrimSpace(string(want)); w != string(body) {
		t.Fatalf("%s is not what the bridge writes; the console reads it: rerun with "+
			"-update-status-records\n got  %s\n want %s", path, body, w)
	}
}

// RT-6.66: the record is written every minute and at once when the state changes. Its state and
// reason are the probe's (a stuck home, a stopped part, which comes first); `since` is the last
// change of state and stays when only the reason changes; its numbers are the gauges'.
func TestTheBridgesStatusRecordFollowsTheProbe(t *testing.T) {
	l := newStatusLab()
	start := l.now
	l.w.tick(true)
	if r := l.last(t); l.published() != 1 || r.State != "ok" || r.Reason != "none" || r.Since != start.Unix() || r.Every != 60 ||
		r.V != 1 || r.Service != "bridge" || r.Started != start.Add(-2*time.Hour).Unix() || r.OldestUndeliveredSec != 0 || r.HomesStuck != 0 {
		t.Fatalf("the first record: %+v", r)
	}
	for range 59 {
		l.now = l.now.Add(time.Second)
		l.w.tick(true)
	}
	if l.published() != 1 {
		t.Fatalf("%d records within a minute", l.published())
	}
	l.now = l.now.Add(time.Second)
	l.w.tick(true)
	if r := l.last(t); l.published() != 2 || r.Since != start.Unix() || r.Iat != l.now.Unix() {
		t.Fatalf("the minute's record: %+v", r)
	}
	// two homes stuck, the oldest post 90 s old: at once
	l.now = l.now.Add(5 * time.Second)
	l.h.stuckOn(true)
	l.h.stuckOn(true)
	l.oldest = l.now.Add(-90 * time.Second)
	stuck := l.now
	l.w.tick(true)
	if r := l.last(t); l.published() != 3 || r.State != "fault" || r.Reason != "homes_stuck" || r.Since != stuck.Unix() ||
		r.HomesStuck != 2 || r.OldestUndeliveredSec != 90 {
		t.Fatalf("the stuck homes' record: %+v", r)
	}
	// a part stops: the reason changes at once, the fault is as old as it was
	l.now = l.now.Add(3 * time.Second)
	l.h.failed.Store(true)
	l.w.tick(true)
	if r := l.last(t); l.published() != 4 || r.State != "fault" || r.Reason != "failed" || r.Since != stuck.Unix() {
		t.Fatalf("the stopped part's record: %+v", r)
	}
	l.now = l.now.Add(time.Second)
	l.h.failed.Store(false)
	l.h.stuckOn(false)
	l.h.stuckOn(false)
	l.oldest = time.Time{}
	l.w.tick(true)
	if r := l.last(t); l.published() != 5 || r.State != "ok" || r.Reason != "none" || r.Since != l.now.Unix() || r.HomesStuck != 0 {
		t.Fatalf("the record once all is well: %+v", r)
	}
}

// seconds moves the lab's clock n seconds on, a tick each second as the writer makes them.
func (l *statusLab) seconds(n int) {
	for range n {
		l.now = l.now.Add(time.Second)
		l.w.tick(true)
	}
}

// RT-6.66: a connection to Mattermost that comes back within a minute is no fault, and the
// record says nothing of it: no record beside the minute's.
func TestAShortBreakOfMattermostIsNoFault(t *testing.T) {
	l := newStatusLab()
	l.w.tick(true)
	l.mmDown = true
	l.seconds(59)
	if r := l.last(t); l.published() != 1 || r.State != "ok" {
		t.Fatalf("59 s without Mattermost: %d records, the last %+v", l.published(), r)
	}
	l.mmDown = false
	l.seconds(1)
	// down again: the minute counts from this break, not from the first
	l.mmDown = true
	l.seconds(59)
	if r := l.last(t); l.published() != 2 || r.State != "ok" || r.Reason != "none" {
		t.Fatalf("a second short break: %d records, the last %+v", l.published(), r)
	}
}

// RT-6.66: after a minute without Mattermost the record says so at once, with the fault as
// old as the break; /healthz stays as it is; with the connection back the record is ok again.
func TestALongBreakOfMattermostIsAFaultSinceItBegan(t *testing.T) {
	l := newStatusLab()
	l.w.tick(true)
	l.seconds(10)
	l.mmDown = true
	l.seconds(1)
	began := l.now
	l.seconds(59) // the minute's record falls in here
	if r := l.last(t); l.published() != 2 || r.State != "ok" {
		t.Fatalf("59 s after the break: %d records, the last %+v", l.published(), r)
	}
	l.seconds(1)
	if r := l.last(t); l.published() != 3 || r.State != "fault" || r.Reason != "mattermost" || r.Since != began.Unix() ||
		r.Iat != began.Add(time.Minute).Unix() {
		t.Fatalf("a minute after the break (began %d): %+v", began.Unix(), r)
	}
	if l.h.failed.Load() || l.h.stuck.Load() != 0 {
		t.Fatal("the record's judgement reached the probe")
	}
	l.mmDown = false
	l.seconds(1)
	if r := l.last(t); l.published() != 4 || r.State != "ok" || r.Reason != "none" || r.Since != l.now.Unix() {
		t.Fatalf("with Mattermost back: %+v", r)
	}
}

// RT-6.66: of several reasons the record names one: a stopped part before a lost Mattermost,
// that before a stuck home; the fault is as old as its first reason.
func TestTheBridgesReasonsHaveAnOrder(t *testing.T) {
	l := newStatusLab()
	l.w.tick(true)
	l.mmDown = true
	l.seconds(30)
	l.h.stuckOn(true)
	l.seconds(1)
	stuck := l.now
	if r := l.last(t); r.Reason != "homes_stuck" || r.Since != stuck.Unix() {
		t.Fatalf("a stuck home within Mattermost's grace: %+v", r)
	}
	l.seconds(30)
	if r := l.last(t); r.State != "fault" || r.Reason != "mattermost" || r.Since != stuck.Unix() || r.HomesStuck != 1 {
		t.Fatalf("Mattermost gone for a minute, a home stuck: %+v", r)
	}
	l.h.failed.Store(true)
	l.seconds(1)
	if r := l.last(t); r.Reason != "failed" || r.Since != stuck.Unix() {
		t.Fatalf("a stopped part as well: %+v", r)
	}
	l.h.failed.Store(false)
	l.mmDown = false
	l.seconds(1)
	if r := l.last(t); r.State != "fault" || r.Reason != "homes_stuck" || r.Since != stuck.Unix() {
		t.Fatalf("Mattermost back, the home still stuck: %+v", r)
	}
}

// RT-6.66: a publish that fails is logged once per process; the writer goes on at its interval,
// never faster, and each try returns: nothing of the mirroring waits for it.
func TestAFailedStatusPublishIsLoggedOnce(t *testing.T) {
	l := newStatusLab()
	l.fail = errors.New("publish presence.service.bridge.v1: refused")
	for range 5 {
		l.w.tick(true)
		l.w.tick(true) // within the minute: no second try
		l.now = l.now.Add(time.Minute)
	}
	if l.published() != 5 {
		t.Fatalf("%d tries in five minutes", l.published())
	}
	if n := strings.Count(l.logs.String(), "the status record was not published"); n != 1 {
		t.Fatalf("logged %d times:\n%s", n, l.logs)
	}
}

// RT-6.66: a part that stops ends the bridge; the writer writes that change as it ends, and
// nothing when the bridge is stopped without one.
func TestTheStatusWriterWritesAStoppedPartAsItEnds(t *testing.T) {
	for _, failed := range []bool{false, true} {
		l := newStatusLab()
		ctx, cancel := context.WithCancel(context.Background())
		done := make(chan struct{})
		go func() { defer close(done); l.w.run(ctx, time.Hour) }()
		deadline := time.Now().Add(5 * time.Second)
		for l.published() < 1 && time.Now().Before(deadline) {
			time.Sleep(time.Millisecond)
		}
		l.h.failed.Store(failed)
		cancel()
		select {
		case <-done:
		case <-time.After(5 * time.Second):
			t.Fatal("the writer did not stop")
		}
		want := map[bool]int{false: 1, true: 2}[failed]
		if r := l.last(t); l.published() != want || (failed && r.Reason != "failed") {
			t.Fatalf("failed %v: %d records, the last %+v", failed, l.published(), r)
		}
	}
}

// statusServer is a NATS server whose one user may publish `allow` only; it returns the
// bridge's connection to it, made as the bridge makes it.
func statusServer(t *testing.T, allow string) *nats.Conn {
	t.Helper()
	kp, err := nkeys.CreateUser()
	if err != nil {
		t.Fatal(err)
	}
	seed, _ := kp.Seed()
	pub, _ := kp.PublicKey()
	seedFile := filepath.Join(t.TempDir(), "bridge.nk")
	if err := os.WriteFile(seedFile, seed, 0o600); err != nil {
		t.Fatal(err)
	}
	srv, err := natsserver.NewServer(&natsserver.Options{
		Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true,
		Nkeys: []*natsserver.NkeyUser{{Nkey: pub, Permissions: &natsserver.Permissions{
			Publish: &natsserver.SubjectPermission{Allow: []string{allow}}}}},
	})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := connect(config.Config{NATSURL: srv.ClientURL(), SeedFile: seedFile, Inbox: "_INBOX_bridge"})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	return nc
}

// logTo sends the process's log (connect's error handler writes there) to a buffer for the test.
func logTo(t *testing.T) *logBuffer {
	t.Helper()
	logs := &logBuffer{}
	before := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(logs, nil)))
	t.Cleanup(func() { slog.SetDefault(before) })
	return logs
}

// RT-6.66, a login service before this release: the bridge's credential has no right to the
// record, NATS refuses it, the writer says so once, the connection's own error log leaves the
// refusal out (it would repeat every minute), and a person's post still goes out on the same
// connection. A refusal of another subject is still logged.
func TestARefusedStatusRecordIsSaidOnceAndThePostsGoOn(t *testing.T) {
	logs := logTo(t)
	nc := statusServer(t, "bus.hu.home.*")
	l := newStatusLab()
	l.w.log, l.w.publish = slog.Default(), inbound.Confirmed{NC: nc}.Publish
	for range 3 {
		l.w.tick(true)
		l.now = l.now.Add(time.Minute)
	}
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	if n := strings.Count(logs.String(), "the status record was not published"); n != 1 {
		t.Fatalf("logged %d times:\n%s", n, logs)
	}
	if strings.Contains(logs.String(), "NATS refused") {
		t.Fatalf("the connection logged the refusal too:\n%s", logs)
	}
	if err := (inbound.Confirmed{NC: nc}).Publish("bus.hu.home.ann", []byte("{}")); err != nil || !nc.IsConnected() {
		t.Fatalf("a person's post after the refusal: %v, connected %v", err, nc.IsConnected())
	}
	if err := (inbound.Confirmed{NC: nc}).Publish("bus.hu.other.ann", []byte("{}")); err == nil {
		t.Fatal("a publish without its right passed")
	}
	deadline := time.Now().Add(5 * time.Second)
	for !strings.Contains(logs.String(), "NATS refused") {
		if time.Now().After(deadline) {
			t.Fatalf("another subject's refusal not logged:\n%s", logs)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// RT-6.66: with the right the login service gives it, the server takes the record and nothing
// is logged.
func TestTheBridgesStatusRecordIsPublishedWithItsRight(t *testing.T) {
	logs := logTo(t)
	nc := statusServer(t, "presence.service.bridge.v1")
	l := newStatusLab()
	l.w.log, l.w.publish = slog.Default(), inbound.Confirmed{NC: nc}.Publish
	l.w.tick(true)
	if err := nc.Flush(); err != nil {
		t.Fatal(err)
	}
	if logs.String() != "" {
		t.Fatalf("logged:\n%s", logs)
	}
}

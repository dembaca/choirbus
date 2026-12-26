package app

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// updateStatusRecords rewrites the console's fixture of the login service's status record from
// the code, the one way it changes; without it the committed file is the contract the console's
// reader is tested against (RT-6.66).
var updateStatusRecords = flag.Bool("update-status-records", false, "rewrite tests/vectors/status-records/auth.json")

// statusLab is a writer with a clock, a state and a publisher the test moves.
type statusLab struct {
	w      *statusWriter
	now    time.Time
	reason string
	known  bool
	fail   error
	mu     sync.Mutex
	got    [][]byte
	logs   *bytes.Buffer
}

func newStatusLab() *statusLab {
	l := &statusLab{now: time.Unix(1800000000, 0), reason: statusReasonNone, known: true, logs: &bytes.Buffer{}}
	l.w = &statusWriter{subject: statusSubject("presence"), started: l.now.Add(-2 * time.Hour),
		now:      func() time.Time { return l.now },
		reason:   func() (string, bool) { return l.reason, l.known },
		lastHour: func(time.Time) (int64, int64) { return 42, 3 },
		publish: func(_ context.Context, subject string, body []byte) error {
			l.mu.Lock()
			defer l.mu.Unlock()
			if subject != "presence.service.auth.v1" {
				return fmt.Errorf("subject %q", subject)
			}
			l.got = append(l.got, body)
			return l.fail
		},
		log: slog.New(slog.NewTextHandler(l.logs, nil))}
	return l
}

// last is the last record published.
func (l *statusLab) last(t *testing.T) statusRecord {
	t.Helper()
	var r statusRecord
	if len(l.got) == 0 {
		t.Fatal("nothing published")
	}
	must(t, json.Unmarshal(l.got[len(l.got)-1], &r))
	return r
}

// RT-6.66: what the login service writes is the console's fixture, byte for byte: the fields in
// their order, a reason always set, and nothing that names a home, an agent, a person or a host.
func TestTheLoginServicesStatusRecordIsTheConsolesFixture(t *testing.T) {
	l := newStatusLab()
	l.w.tick(context.Background())
	body := l.got[0]
	if len(body) > 512 { // PRESENCE takes 4 KiB a message (consumers/streams.go)
		t.Fatalf("the record has %d bytes", len(body))
	}
	var fields map[string]any
	must(t, json.Unmarshal(body, &fields))
	keys := make([]string, 0, len(fields))
	for k := range fields {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	if want := "every iat logins_1h reason refused_1h service since started state v"; strings.Join(keys, " ") != want {
		t.Fatalf("fields %v; want %s", keys, want)
	}
	dir := filepath.Join("..", "..", "..", "..", "tests", "vectors", "status-records")
	path := filepath.Join(dir, "auth.json")
	if *updateStatusRecords {
		must(t, os.MkdirAll(dir, 0o755))
		must(t, os.WriteFile(path, append(bytes.Clone(body), '\n'), 0o644))
		return
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("%s: %v (rerun with -update-status-records)", path, err)
	}
	if w := strings.TrimSpace(string(want)); w != string(body) {
		t.Fatalf("%s is not what the login service writes; the console reads it: rerun with "+
			"-update-status-records\n got  %s\n want %s", path, body, w)
	}
}

// RT-6.66: the record is written every minute and at once when the state changes; `since` is the
// last change of state, the reason one of the closed list, "none" while ok; nothing is written
// while the state is not known.
func TestTheStatusRecordIsWrittenEveryMinuteAndAtOnceAtAChange(t *testing.T) {
	l := newStatusLab()
	ctx := context.Background()
	l.known = false
	l.w.tick(ctx)
	if len(l.got) != 0 {
		t.Fatal("a record before the first probe")
	}
	l.known = true
	start := l.now
	l.w.tick(ctx)
	if r := l.last(t); len(l.got) != 1 || r.State != statusOK || r.Reason != statusReasonNone || r.Since != start.Unix() ||
		r.Every != 60 || r.V != 1 || r.Service != "auth" || r.Started != start.Add(-2*time.Hour).Unix() || r.Logins1h != 42 || r.Refused1h != 3 {
		t.Fatalf("the first record: %+v (%d published)", r, len(l.got))
	}
	for range 59 { // nothing within the minute
		l.now = l.now.Add(time.Second)
		l.w.tick(ctx)
	}
	if len(l.got) != 1 {
		t.Fatalf("%d records within a minute", len(l.got))
	}
	l.now = l.now.Add(time.Second)
	l.w.tick(ctx)
	if r := l.last(t); len(l.got) != 2 || r.Since != start.Unix() || r.Iat != l.now.Unix() {
		t.Fatalf("the minute's record: %+v (%d published)", r, len(l.got))
	}
	// Keycloak stops answering: at once, with the time of the change
	l.now = l.now.Add(7 * time.Second)
	l.reason = statusReasonKeycloak
	changed := l.now
	l.w.tick(ctx)
	if r := l.last(t); len(l.got) != 3 || r.State != statusFault || r.Reason != "keycloak" || r.Since != changed.Unix() {
		t.Fatalf("the fault's record: %+v (%d published)", r, len(l.got))
	}
	l.now = l.now.Add(time.Minute)
	l.w.tick(ctx)
	if r := l.last(t); len(l.got) != 4 || r.State != statusFault || r.Since != changed.Unix() {
		t.Fatalf("the fault a minute on: %+v", r)
	}
	l.now = l.now.Add(time.Second)
	l.reason = statusReasonNone
	l.w.tick(ctx)
	if r := l.last(t); len(l.got) != 5 || r.State != statusOK || r.Reason != "none" || r.Since != l.now.Unix() {
		t.Fatalf("the record once it answers again: %+v", r)
	}
}

// RT-6.66: a publish that fails is logged once per process, and the writer goes on at its
// interval, never faster.
func TestAFailedStatusPublishIsLoggedOnce(t *testing.T) {
	l := newStatusLab()
	l.fail = errors.New("refused: no right")
	for range 5 {
		l.w.tick(context.Background())
		l.w.tick(context.Background()) // within the minute: no second try
		l.now = l.now.Add(time.Minute)
	}
	if len(l.got) != 5 {
		t.Fatalf("%d tries in five minutes", len(l.got))
	}
	if n := strings.Count(l.logs.String(), "the status record was not published"); n != 1 {
		t.Fatalf("logged %d times:\n%s", n, l.logs)
	}
	if strings.Contains(l.logs.String(), "level=ERROR") {
		t.Fatalf("an error line:\n%s", l.logs)
	}
}

// statusServer is a NATS server whose user may publish `allow` only.
func statusServer(t *testing.T, user nkeys.KeyPair, allow ...string) string {
	t.Helper()
	pub, _ := user.PublicKey()
	opts := &server.Options{
		Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true,
		Nkeys: []*server.NkeyUser{{Nkey: pub, Permissions: &server.Permissions{
			Publish: &server.SubjectPermission{Allow: allow}}}},
	}
	srv, err := server.NewServer(opts)
	must(t, err)
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	return fmt.Sprintf("nats://127.0.0.1:%d", srv.Addr().(*net.TCPAddr).Port)
}

// RT-6.66, a NATS server whose configuration lacks the new right: the server refuses the
// record, the writer says so once, the connection's own error log leaves the refusal out
// (it would repeat every minute), and the connection stays up for everything else the login
// service does on it. A refusal of another subject is still logged.
func TestARefusedStatusRecordIsSaidOnceAndTheConnectionGoesOn(t *testing.T) {
	user, _ := nkeys.CreateUser()
	url := statusServer(t, user, "presence.attest.*.v1")
	logs := &syncBuffer{}
	log := slog.New(slog.NewTextHandler(logs, nil))
	s := Settings{}
	s.Callout.Subjects.Presence = "presence"
	nc, err := nats.Connect(url, connectOptions(s, url, "authd-js", user, log)...)
	must(t, err)
	defer nc.Close()
	l := newStatusLab()
	l.w.log, l.w.publish = log, confirmedPublish(nc)
	for range 3 {
		l.w.tick(context.Background())
		l.now = l.now.Add(time.Minute)
	}
	must(t, nc.Flush())
	if n := strings.Count(logs.String(), "the status record was not published"); n != 1 {
		t.Fatalf("logged %d times:\n%s", n, logs)
	}
	if strings.Contains(logs.String(), "NATS error") {
		t.Fatalf("the connection logged the refusal too:\n%s", logs)
	}
	// the connection is as it was: an allowed publish passes, another refusal is logged
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := confirmedPublish(nc)(ctx, "presence.attest.a.v1", []byte("{}")); err != nil || !nc.IsConnected() {
		t.Fatalf("the connection after the refusal: %v, connected %v", err, nc.IsConnected())
	}
	must(t, nc.Publish("presence.identity.a.v1", []byte("{}")))
	must(t, nc.Flush())
	deadline := time.Now().Add(5 * time.Second)
	for !strings.Contains(logs.String(), "NATS error") {
		if time.Now().After(deadline) {
			t.Fatalf("another subject's refusal not logged:\n%s", logs)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// RT-6.66: with the right, the server takes the record and nothing is logged.
func TestTheStatusRecordIsPublishedWithItsRight(t *testing.T) {
	user, _ := nkeys.CreateUser()
	url := statusServer(t, user, consumers.ServiceStatusSubject("presence", "auth"))
	logs := &syncBuffer{}
	log := slog.New(slog.NewTextHandler(logs, nil))
	s := Settings{}
	s.Callout.Subjects.Presence = "presence"
	nc, err := nats.Connect(url, connectOptions(s, url, "authd-js", user, log)...)
	must(t, err)
	defer nc.Close()
	l := newStatusLab()
	l.w.log, l.w.publish = log, confirmedPublish(nc)
	l.w.tick(context.Background())
	must(t, nc.Flush())
	if logs.String() != "" {
		t.Fatalf("logged:\n%s", logs)
	}
}

// RT-6.66: without a connection the publish fails within its own time, in the writer's own
// goroutine, and run ends with its context: nothing of the logins waits for it.
func TestTheStatusWriterStopsWithItsContext(t *testing.T) {
	l := newStatusLab()
	l.fail = nats.ErrConnectionClosed
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); l.w.run(ctx, time.Millisecond) }()
	time.Sleep(20 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the writer did not stop")
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if len(l.got) != 1 { // the clock stands still: one try, no retry within the minute
		t.Fatalf("%d tries", len(l.got))
	}
}

// syncBuffer is a log buffer two goroutines may use.
type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

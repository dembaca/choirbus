package consumers

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// #1017: the lab's rollout of 0.120.0 stopped on `stream PROMPTS: jetstream
// 500/10028: insufficient memory resources available`. A server without room
// for an optional stream (GOALS, ASKCARDS, TRUST, PROMPTS) is mended by its
// operator, like a missing right: the login service starts with that stream's
// records off, names what the server needs, and makes the stream once there
// is room. The core streams (BUS, PRESENCE, STATS) still stop the start.

func TestNoRoomIsJetStreamsAnswerOfTooSmallAStore(t *testing.T) {
	for _, code := range []int{errAccountResources, errNoResources, errMaxStreams, errNoMemory, errNoStorage, errNoLimits, errStreamMaxBytes} {
		err := streamErr(PromptsStream, &apiError{Code: 500, ErrCode: code, Desc: "no room"})
		if !noRoom(err) {
			t.Errorf("%d: not taken as no room: %v", code, err)
		}
	}
	for _, err := range []error{
		&apiError{Code: 404, ErrCode: errStreamNotFound},
		&apiError{Code: 400, ErrCode: errStreamNameInUse},
		streamErr(PromptsStream, nats.ErrTimeout),
		ErrUnsafeStream,
		errors.New("jetstream 500/10028"),
	} {
		if noRoom(err) {
			t.Errorf("taken as no room: %v", err)
		}
	}
}

// The line names what the operator gives the server: the stream's size in the
// store it is kept in, or the account's limit.
func TestTheNoRoomLineNamesWhatTheServerNeeds(t *testing.T) {
	prompts := streamStarter{stream: PromptsStream, bytes: DefaultPromptsMaxBytes, memory: true}
	goals := streamStarter{stream: GoalsStream, bytes: DefaultGoalsMaxBytes}
	for _, c := range []struct {
		s    streamStarter
		code int
		want []string
	}{
		{prompts, errNoMemory, []string{"4 MiB in memory", "max_memory_store", "max_mem"}},
		{goals, errNoStorage, []string{"1024 MiB on file", "max_file_store", "max_file"}},
		{goals, errAccountResources, []string{"1024 MiB on file", "max_file_store"}},
		{prompts, errMaxStreams, []string{"max_streams"}},
		{goals, errStreamMaxBytes, []string{"1024 MiB", "max_bytes"}},
		{goals, errNoLimits, []string{"no JetStream limits", "max_mem", "max_file"}},
	} {
		got := c.s.roomHint(streamErr(c.s.stream, &apiError{Code: 500, ErrCode: c.code}))
		for _, w := range c.want {
			if !strings.Contains(got, w) {
				t.Errorf("%s %d: %q lacks %q", c.s.stream, c.code, got, w)
			}
		}
	}
}

// A stream with no room is tried again in the background, one line that it is
// off, and taken once the server has room, without a restart.
func TestAStreamWithNoRoomIsTriedAgain(t *testing.T) {
	var tries atomic.Int32
	var off atomic.Bool
	logs := &lockedBuf{}
	log := slog.New(slog.NewTextHandler(logs, &slog.HandlerOptions{Level: slog.LevelDebug}))
	s := streamStarter{
		what: "the permission prompts", stream: PromptsStream, off: &off, need: "rights", bytes: DefaultPromptsMaxBytes, memory: true,
		ensure: func(context.Context) error {
			if tries.Add(1) <= 3 {
				return streamErr(PromptsStream, &apiError{Code: 500, ErrCode: errNoMemory, Desc: "insufficient memory resources available"})
			}
			return nil
		},
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done, err := s.start(ctx, &Manager{log: log}, nil, time.Second, 20*time.Millisecond, time.Hour)
	if err != nil {
		t.Fatalf("no room stopped the start: %v", err)
	}
	if !off.Load() {
		t.Fatal("the prompts are on without their stream")
	}
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatalf("the stream was not taken once there was room: %s", logs)
	}
	if off.Load() || !strings.Contains(logs.String(), "the permission prompts are on") {
		t.Fatalf("the prompts are not on: %s", logs)
	}
	if n := strings.Count(logs.String(), "are off"); n != 1 {
		t.Fatalf("%d lines that they are off, want 1: %s", n, logs)
	}
	if !strings.Contains(logs.String(), "max_memory_store") || strings.Contains(logs.String(), "rights") {
		t.Fatalf("the line names the rights, not the room: %s", logs)
	}
}

// Against a real nats-server whose memory store is smaller than PROMPTS: the
// start goes on with the prompts off and the server's own error named; BUS,
// on a file store too small for it, still stops the start.
func TestAServerWithoutRoomStartsWithThePromptsOff(t *testing.T) {
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true,
		JetStreamMaxMemory: 1 << 20, JetStreamMaxStore: 2 << 30})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	logs := &lockedBuf{}
	log := slog.New(slog.NewTextHandler(logs, nil))
	m, err := New(nc, Config{Bus: "bus", Presence: "presence", Log: log})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	done, err := PromptsStarter{M: m, Wait: time.Hour}.Start(ctx)
	if err != nil {
		t.Fatalf("a server without room for PROMPTS stopped the start: %v", err)
	}
	t.Cleanup(func() { cancel(); <-done })
	if m.PromptsOn() {
		t.Fatal("the prompts are on without their stream")
	}
	for _, w := range []string{"the permission prompts are off", fmt.Sprint(errNoMemory), "4 MiB in memory", "max_memory_store"} {
		if !strings.Contains(logs.String(), w) {
			t.Fatalf("the line lacks %q: %s", w, logs)
		}
	}
	// GOALS on file fits and comes at once.
	gd, err := GoalsStarter{M: m}.Start(ctx)
	if err != nil {
		t.Fatal(err)
	}
	select {
	case <-gd:
	case <-time.After(5 * time.Second):
		t.Fatal("GOALS did not come on a server with room for it")
	}
	if !m.GoalsOn() {
		t.Fatal("the goal records are off")
	}
}

func TestACoreStreamWithoutRoomStillStopsTheStart(t *testing.T) {
	srv, err := server.NewServer(&server.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true,
		JetStreamMaxMemory: 1 << 20, JetStreamMaxStore: 64 << 20})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	m, err := New(nc, Config{Bus: "bus", Presence: "presence"})
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	err = m.EnsureCoreStreams(ctx)
	if err == nil || !noRoom(err) || !strings.Contains(err.Error(), "stream "+BusStream) {
		t.Fatalf("BUS without room: %v", err)
	}
}

// lockedBuf is a log buffer the starter's goroutine and the test share.
type lockedBuf struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (l *lockedBuf) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuf) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}

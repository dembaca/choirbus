package requests

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"net"
	"net/url"
	"sync"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
)

// NATS goes away in the middle of a document's answer (RT-6.23 step 5): the slot
// and the memory behind it are free again within the lane's deadline.

// away passes a client's bytes on to the server until it has seen `after`
// publishes for alice; from then on it only counts them. What the server sends
// still arrives, so the client sees no broken connection, just no word back.
type away struct {
	after int
	mu    sync.Mutex
	seen  []byte
}

func (a *away) Read(p []byte, from io.Reader) (int, bool, error) {
	n, err := from.Read(p)
	a.mu.Lock()
	defer a.mu.Unlock()
	a.seen = append(a.seen, p[:n]...)
	return n, bytes.Count(a.seen, []byte("PUB deliver.alice.")) < a.after, err
}

func (a *away) tried() int {
	a.mu.Lock()
	defer a.mu.Unlock()
	return bytes.Count(a.seen, []byte("PUB deliver.alice."))
}

func (a *away) pass(client, server net.Conn) {
	buf := make([]byte, 64<<10)
	for {
		n, open, err := a.Read(buf, client)
		if err != nil {
			return
		}
		if open {
			_, _ = server.Write(buf[:n])
		}
	}
}

// through connects a client to the server by way of a.
func through(t *testing.T, server string, a *away, opts ...nats.Option) *nats.Conn {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	to, err := url.Parse(server)
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		client, err := ln.Accept()
		if err != nil {
			return
		}
		up, err := net.Dial("tcp", to.Host)
		if err != nil {
			return
		}
		go func() { _, _ = io.Copy(client, up) }()
		a.pass(client, up)
	}()
	nc, err := nats.Connect("nats://"+ln.Addr().String(), append(opts, nats.NoReconnect())...)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	return nc
}

func TestASlotIsFreeInTimeWhenNATSGoesAwayInAnAnswer(t *testing.T) {
	const deadline = 300 * time.Millisecond
	srv, direct := start(t)
	line := &away{after: 3}
	bridge := through(t, srv.ClientURL(), line)
	began := make(chan string, 2)
	startHandler(t, srv, bridge, &Handler{Log: quiet, Prefix: "req",
		Lane: &Lane{Takes: func(Request) bool { return true }, Slots: 1, Wait: time.Minute, Deadline: deadline},
		Handlers: map[string]Piece{"file": func(_ context.Context, agent string, _ Request) ([]Reply, error) {
			began <- agent
			return parts(20), nil
		}}})
	t.Cleanup(bridge.Close) // first: the run's end would wait for it
	publish(t, direct, "req.file.alice", body("file", fmt.Sprintf("%016d", 1)))
	<-began
	time.Sleep(deadline + 200*time.Millisecond)
	publish(t, direct, "req.file.bob", body("file", fmt.Sprintf("%016d", 2)))
	select {
	case <-began:
	case <-time.After(200 * time.Millisecond):
		t.Fatal("the slot is still taken after the deadline")
	}
	if n := line.tried(); n != line.after {
		t.Fatalf("%d parts tried, the third did not go out", n)
	}
}

// The parts of a piece that returns after the deadline stay unsent.
func TestAfterTheDeadlineNoPartGoesOut(t *testing.T) {
	srv, nc := start(t)
	ch := watch(t, nc)
	startHandler(t, srv, nc, &Handler{Log: quiet, Prefix: "req",
		Lane: &Lane{Takes: func(Request) bool { return true }, Slots: 1, Wait: time.Minute, Deadline: 20 * time.Millisecond},
		Handlers: map[string]Piece{"file": func(ctx context.Context, _ string, _ Request) ([]Reply, error) {
			<-ctx.Done()
			return parts(3), nil
		}}})
	publish(t, nc, "req.file.alice", body("file", fmt.Sprintf("%016d", 1)))
	none(t, ch, 200*time.Millisecond)
}

// A part the server refuses ends the answer: the workers' pool and a lane alike.
func TestNoPartIsTriedAfterARefusedOne(t *testing.T) {
	bridge := &natsserver.User{Username: "bridge", Password: "x", Permissions: &natsserver.Permissions{
		Publish: &natsserver.SubjectPermission{Deny: []string{"deliver.>"}}}}
	srv, err := natsserver.NewServer(&natsserver.Options{Host: "127.0.0.1", Port: -1, NoLog: true, NoSigs: true,
		Users: []*natsserver.User{bridge, {Username: "test", Password: "x"}}})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	line := &away{after: 1000}
	h := &Handler{Log: quiet, Prefix: "req", Handlers: map[string]Piece{
		"file": func(context.Context, string, Request) ([]Reply, error) { return parts(20), nil }}}
	startHandler(t, srv, through(t, srv.ClientURL(), line, nats.UserInfo("bridge", "x")), h)
	direct, err := nats.Connect(srv.ClientURL(), nats.UserInfo("test", "x"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(direct.Close)
	publish(t, direct, "req.file.alice", body("file", fmt.Sprintf("%016d", 1)))
	for end := time.Now().Add(3 * time.Second); line.tried() == 0 && time.Now().Before(end); {
		time.Sleep(5 * time.Millisecond)
	}
	time.Sleep(200 * time.Millisecond)
	if _, bad := h.Failure(); !bad || line.tried() != 1 {
		t.Fatalf("%d parts tried, failure %v", line.tried(), bad)
	}
}

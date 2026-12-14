package callout

import (
	"bufio"
	"errors"
	"net"
	"os"
	"strings"
	"testing"
	"time"
)

// #1002: nats-server sends a client its first PING 2 to 2.4 s after the CONNECT
// (firstClientPingInterval), also while the auth callout still decides. A login that
// takes longer gets that PING before the PONG nats.go waits for, and nats.go gives up
// with "nats: expected 'PONG', got 'PING'". The service's own timeout (1.5 s by
// default) answers well before that; the lab runs with up to 2.8 s, since JetStream is
// slow under -race, and a login without a goals consumer waits half of it
// (consumers.goalsSoft). So the lab's server keeps the first PING to the ping interval
// (DisableShortFirstPing in newLabCfg). A raw client that sends CONNECT and no PING
// sees whether the server pings it in the first 3 s; admin skips the callout, so the
// answer does not wait on a login.
func TestTheLabServerSendsNoShortFirstPing(t *testing.T) {
	l := newLab(t)
	conn, err := net.Dial("tcp", strings.TrimPrefix(l.url, "nats://"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	r := bufio.NewReader(conn)
	if _, err := r.ReadString('\n'); err != nil { // INFO
		t.Fatal(err)
	}
	if _, err := conn.Write([]byte(`CONNECT {"user":"admin","pass":"pwd","verbose":false,"protocol":1}` + "\r\n")); err != nil {
		t.Fatal(err)
	}
	_ = conn.SetReadDeadline(time.Now().Add(3 * time.Second))
	line, err := r.ReadString('\n')
	switch {
	case err == nil:
		t.Fatalf("the server sent %q within 3 s of the CONNECT: a login slower than that fails in nats.go", strings.TrimSpace(line))
	case !errors.Is(err, os.ErrDeadlineExceeded):
		t.Fatal(err)
	}
}

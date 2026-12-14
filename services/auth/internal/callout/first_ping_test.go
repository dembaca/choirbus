package callout

import (
	"bufio"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
)

// #1006: the server of the shipped configuration sends a client its first PING no
// sooner than the longest login the login service may take (MaxRequestTimeout, the
// bound on CB_AUTH_REQUEST_TIMEOUT) plus the time it has to send its answer
// (answerMargin). A client that sends CONNECT and no PING must see nothing in that
// window, and the PING after it. The callout's static user skips the callout, so the
// window measures the server's timer alone. The window starts before the CONNECT is
// written and load only delays the server's timer, so a slow machine cannot turn this
// red; a nats-server that pings sooner does.
func TestTheShippedServerPingsNoSoonerThanTheLongestLogin(t *testing.T) {
	opts, k := exampleConfig(t)
	opts.Host, opts.Port = "127.0.0.1", -1
	opts.NoLog, opts.NoSigs = true, true
	srv, err := server.NewServer(opts)
	if err != nil {
		t.Fatalf("the server refuses the example: %v", err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)

	pem, err := os.ReadFile(k.certFile)
	if err != nil {
		t.Fatal(err)
	}
	pool := x509.NewCertPool()
	pool.AppendCertsFromPEM(pem)
	raw, err := net.Dial("tcp", srv.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	conn := tls.Client(raw, &tls.Config{RootCAs: pool, ServerName: "127.0.0.1", MinVersion: tls.VersionTLS12})
	t.Cleanup(func() { _ = conn.Close() })
	r := bufio.NewReader(conn)
	line, err := r.ReadString('\n') // INFO {...}
	if err != nil {
		t.Fatal(err)
	}
	var info struct {
		Nonce string `json:"nonce"`
	}
	if err := json.Unmarshal([]byte(strings.TrimPrefix(strings.TrimSpace(line), "INFO ")), &info); err != nil || info.Nonce == "" {
		t.Fatalf("INFO without a nonce: %q, %v", line, err)
	}
	sig, err := k.svcUser.Sign([]byte(info.Nonce))
	if err != nil {
		t.Fatal(err)
	}
	connect, _ := json.Marshal(map[string]any{"nkey": k.svcPub, "sig": base64.RawURLEncoding.EncodeToString(sig),
		"verbose": false, "pedantic": false, "protocol": 1})
	// The window starts before the CONNECT goes out: the server arms its timer only
	// once it has the CONNECT, so a test goroutine held up here ends the window early,
	// never late.
	start := time.Now()
	if _, err := conn.Write([]byte("CONNECT " + string(connect) + "\r\n")); err != nil {
		t.Fatal(err)
	}
	window := MaxRequestTimeout + answerMargin
	_ = conn.SetReadDeadline(start.Add(window))
	switch line, err := r.ReadString('\n'); {
	case err == nil:
		t.Fatalf("the server sent %q within %s of the CONNECT: a login of up to %s would fail in nats.go",
			strings.TrimSpace(line), window, MaxRequestTimeout)
	case !errors.Is(err, os.ErrDeadlineExceeded):
		t.Fatal(err)
	}
	// and the timer is real: the first PING comes after the window
	_ = conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	if line, err := r.ReadString('\n'); err != nil || strings.TrimSpace(line) != "PING" {
		t.Fatalf("after the window: %q, %v; want the server's first PING", line, err)
	}
}

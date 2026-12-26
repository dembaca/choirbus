package main

import (
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/reader"
)

const quietPage = `# HELP choirbus_bridge_connected Whether the bridge's connection is up.
# TYPE choirbus_bridge_connected gauge
choirbus_bridge_connected{to="nats"} 1
choirbus_bridge_connected{to="mattermost"} 0
# HELP choirbus_bridge_homes_stuck Homes that have been retrying for too long or whose reader stopped.
# TYPE choirbus_bridge_homes_stuck gauge
choirbus_bridge_homes_stuck 0
# HELP choirbus_bridge_failed Whether a part the bridge cannot run without has stopped.
# TYPE choirbus_bridge_failed gauge
choirbus_bridge_failed 0
# HELP choirbus_bridge_oldest_undelivered_seconds Age of the oldest bus post not yet in Mattermost, 0 with none.
# TYPE choirbus_bridge_oldest_undelivered_seconds gauge
choirbus_bridge_oldest_undelivered_seconds 0
`

func TestTheMetricsPage(t *testing.T) {
	h := &health{}
	var since time.Time
	m := bridgeMetrics{health: h, nats: func() bool { return true }, mattermost: func() bool { return false },
		oldest: func() (time.Time, bool) { return since, !since.IsZero() }}
	ask := func(method, path string) *httptest.ResponseRecorder {
		w := httptest.NewRecorder()
		m.ServeHTTP(w, httptest.NewRequest(method, path, nil))
		return w
	}
	w := ask(http.MethodGet, "/metrics")
	got := []string{http.StatusText(w.Code), w.Header().Get("Content-Type"), w.Body.String()}
	want := []string{"OK", "text/plain; version=0.0.4; charset=utf-8", quietPage}
	if !slices.Equal(got, want) {
		t.Fatalf("%q, want %q", got, want)
	}
	h.stuckOn(true)
	h.failed.Store(true)
	since = time.Now().Add(-time.Hour)
	body := ask(http.MethodGet, "/metrics").Body.String()
	for _, want := range []string{"\nchoirbus_bridge_homes_stuck 1\n", "\nchoirbus_bridge_failed 1\n",
		"\nchoirbus_bridge_oldest_undelivered_seconds 3600."} {
		if !strings.Contains(body, want) {
			t.Fatalf("no %q in\n%s", want, body)
		}
	}
	for _, c := range []struct {
		method, path string
		status       int
	}{
		{http.MethodHead, "/metrics", http.StatusOK},
		{http.MethodPost, "/metrics", http.StatusMethodNotAllowed},
		{http.MethodGet, "/healthz", http.StatusNotFound},
		{http.MethodPost, "/", http.StatusNotFound},
		{http.MethodGet, "/metrics/", http.StatusNotFound},
	} {
		if got := ask(c.method, c.path).Code; got != c.status {
			t.Fatalf("%s %s: %d, want %d", c.method, c.path, got, c.status)
		}
	}
}

// freeAddr is a loopback address nothing listens on.
func freeAddr(t *testing.T) string {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = ln.Close() }()
	return ln.Addr().String()
}

// answers says whether something serves /metrics on addr.
func answers(addr string) bool {
	client := &http.Client{Timeout: time.Second}
	res, err := client.Get("http://" + addr + "/metrics")
	if err != nil {
		return false
	}
	_ = res.Body.Close()
	return true
}

var (
	quiet = slog.New(slog.NewTextHandler(io.Discard, nil))
	page  = http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { _, _ = io.WriteString(w, "page") })
)

// served says whether addr answers while the bridge serves with metrics on listen.
func served(t *testing.T, listen, addr string) bool {
	t.Helper()
	stop, err := serve(config.Config{Listen: "127.0.0.1:0", MetricsListen: listen}, http.NotFoundHandler(), page, quiet)
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	return answers(addr)
}

func TestTheMetricsListenerOffAndOn(t *testing.T) {
	addr := freeAddr(t)
	if served(t, "", addr) {
		t.Fatal("off, yet something answers")
	}
	if !served(t, addr, addr) {
		t.Fatal("on, yet nothing answers")
	}
}

func TestAnUnbindableMetricsListenerFailsTheStart(t *testing.T) {
	taken, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = taken.Close() }()
	main := freeAddr(t)
	_, err = serve(config.Config{Listen: main, MetricsListen: taken.Addr().String()}, page, page, quiet)
	if err == nil || !strings.Contains(err.Error(), "CB_BRIDGE_METRICS_LISTEN_ADDR") {
		t.Fatalf("an address in use: %v", err)
	}
	if answers(main) {
		t.Fatal("the main listener stays open after a failed start")
	}
}

// The oldest across the carried homes; a home that is stopped takes its age with it.
func TestCarrierOldestUndelivered(t *testing.T) {
	c := &carrier{log: quiet, running: map[string]*carried{}}
	if _, ok := c.oldestUndelivered(); ok {
		t.Fatal("no home, yet a post waits")
	}
	at := time.Now()
	for home, back := range map[string]time.Duration{"a": time.Minute, "b": time.Hour, "c": 0} {
		h := &carried{cancel: func() {}, done: make(chan struct{}), reader: &reader.Reader{Home: home}}
		close(h.done)
		if back > 0 {
			h.reader.MarkUndelivered(at.Add(-back))
		}
		c.running[home] = h
	}
	if since, ok := c.oldestUndelivered(); !ok || !since.Equal(at.Add(-time.Hour)) {
		t.Fatalf("oldest %v %v", since, ok)
	}
	c.stop("b", c.running["b"])
	if since, ok := c.oldestUndelivered(); !ok || !since.Equal(at.Add(-time.Minute)) {
		t.Fatalf("after b stopped: %v %v", since, ok)
	}
}

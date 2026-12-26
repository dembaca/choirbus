package app

import (
	"context"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/callout"
	"github.com/dembaca/choirbus/services/auth/internal/metrics"
	"github.com/dembaca/choirbus/services/auth/internal/theft"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

type noVerifier struct{}

func (noVerifier) Verify(context.Context, string) (token.Identity, error) {
	return token.Identity{}, token.ErrInvalid
}

type noChannels struct{}

func (noChannels) Memberships(context.Context, string, []string) (map[string]bool, error) {
	return nil, nil
}

// watchLab is what watchMetrics reads, with a Keycloak that tells of each
// probe and a stream reader that tells of each read.
type watchLab struct {
	probes chan struct{}
	reads  chan string
	parts  metricsParts
	token  token.Config
	log    *slog.Logger
}

func newWatchLab(t *testing.T) *watchLab {
	t.Helper()
	l := &watchLab{probes: make(chan struct{}, 16), reads: make(chan string, 64),
		log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	kc := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		l.probes <- struct{}{}
		_, _ = w.Write([]byte(`{"keys":[{"kty":"RSA"}]}`))
	}))
	t.Cleanup(kc.Close)
	issuer, _ := nkeys.CreateAccount()
	cfg := callout.Config{Account: "BUS", MemberGroup: "bus", Limit: callout.Limit{Off: true}}.WithDefaults()
	svc, err := callout.New(cfg, issuer, nil, noVerifier{}, noChannels{}, nil, l.log)
	must(t, err)
	l.token = token.Config{JWKSURL: kc.URL}
	l.parts = metricsParts{svc: svc, guard: &theft.Guard{},
		streams: &streamSizes{names: []string{"BUS"}, info: func(_ context.Context, name string) (uint64, int64, error) {
			l.reads <- name
			return 10, 100, nil
		}}}
	return l
}

// awaitBoth waits for a probe of Keycloak and a read of a stream.
func (l *watchLab) awaitBoth(t *testing.T) {
	t.Helper()
	for _, c := range []<-chan struct{}{l.probes, readSignal(l.reads)} {
		select {
		case <-c:
		case <-time.After(5 * time.Second):
			t.Fatal("no probe of Keycloak or no read of a stream")
		}
	}
}

// readSignal turns the first read into a signal.
func readSignal(reads <-chan string) <-chan struct{} {
	c := make(chan struct{})
	go func() { <-reads; close(c) }()
	return c
}

// ADR-044 point 1: without a page nothing is added and no stream is read. The
// probe of Keycloak is no longer the page's: it runs for the status record too
// (RT-6.66, probeKeycloak).
func TestWatchMetricsWithoutAPageDoesNothing(t *testing.T) {
	l := newWatchLab(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	watchMetrics(ctx, nil, l.parts, l.log)
	select {
	case <-l.probes:
		t.Fatal("the page probed Keycloak")
	case name := <-l.reads:
		t.Fatalf("the stream %s read without a page", name)
	case <-time.After(100 * time.Millisecond):
	}
}

// RT-6.66: the probe of Keycloak runs without a metrics page, and the status
// record's reason follows it: not known before the first probe, none while
// Keycloak answers, keycloak while it does not.
func TestTheProbeOfKeycloakRunsWithoutAPage(t *testing.T) {
	if _, known := statusReason(nil)(); known {
		t.Fatal("a state without a probe")
	}
	l := newWatchLab(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	probe := probeKeycloak(ctx, l.token, l.log)
	select {
	case <-l.probes:
	case <-time.After(5 * time.Second):
		t.Fatal("no probe of Keycloak")
	}
	reason := statusReason(probe)
	deadline := time.Now().Add(5 * time.Second)
	for {
		if r, known := reason(); known && r == statusReasonNone {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the reason never became none")
		}
		time.Sleep(10 * time.Millisecond)
	}
	down, err := token.NewProbe(token.Config{JWKSURL: "http://127.0.0.1:1/keys"}, nil)
	must(t, err)
	if _, known := statusReason(down)(); known {
		t.Fatal("a state before the first probe")
	}
	_ = down.Check(context.Background())
	if r, known := statusReason(down)(); !known || r != statusReasonKeycloak {
		t.Fatalf("reason %q, known %v; want keycloak", r, known)
	}
}

// ADR-044 point 1: with the page on, the login service's page holds the
// callout's logins, the blocked sessions, Keycloak's probe and the streams'
// sizes, in that order.
func TestWatchMetricsPutsTheLoginServicesNumbersOnThePage(t *testing.T) {
	l := newWatchLab(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	reg := &metrics.Registry{}
	l.parts.probe = probeKeycloak(ctx, l.token, l.log)
	watchMetrics(ctx, reg, l.parts, l.log)
	l.awaitBoth(t)
	got := gatherUntil(reg, []string{"choirbus_auth_keycloak_up 1\n", "choirbus_auth_stream_limit_bytes{"}, 5*time.Second)
	want := "choirbus_auth_logins_total choirbus_auth_login_duration_seconds choirbus_auth_credentials_live " +
		"choirbus_auth_blocked_sessions choirbus_auth_keycloak_up choirbus_auth_stream_bytes choirbus_auth_stream_limit_bytes"
	if names := familyNames(got); names != want {
		t.Fatalf("families %q; want %q", names, want)
	}
	if !strings.Contains(got, "choirbus_auth_keycloak_up 1\n") {
		t.Fatalf("Keycloak not up:\n%s", got)
	}
}

// gatherUntil writes reg's page until it holds every one of parts, or within
// runs out; it returns the last page.
func gatherUntil(reg *metrics.Registry, parts []string, within time.Duration) string {
	deadline := time.Now().Add(within)
	for {
		var b strings.Builder
		_ = metrics.Write(&b, reg.Gather())
		page := b.String()
		if holdsAll(page, parts) || time.Now().After(deadline) {
			return page
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// holdsAll: page holds every one of parts.
func holdsAll(page string, parts []string) bool {
	for _, p := range parts {
		if !strings.Contains(page, p) {
			return false
		}
	}
	return true
}

// familyNames are the page's families in order, space-separated.
func familyNames(page string) string {
	var names []string
	for _, line := range strings.Split(page, "\n") {
		if rest, ok := strings.CutPrefix(line, "# TYPE "); ok {
			names = append(names, strings.Fields(rest)[0])
		}
	}
	return strings.Join(names, " ")
}

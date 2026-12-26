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

// ADR-044 point 1: with the page on, the login service's page holds the
// callout's logins, the blocked sessions, Keycloak's probe and the streams'
// sizes, in that order; without it nothing is added, nothing probes Keycloak
// and no stream is read.
func TestWatchMetricsPutsTheLoginServicesNumbersOnThePage(t *testing.T) {
	probes := make(chan struct{}, 16)
	kc := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		probes <- struct{}{}
		_, _ = w.Write([]byte(`{"keys":[{"kty":"RSA"}]}`))
	}))
	defer kc.Close()
	issuer, _ := nkeys.CreateAccount()
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	cfg := callout.Config{Account: "BUS", MemberGroup: "bus", Limit: callout.Limit{Off: true}}.WithDefaults()
	svc, err := callout.New(cfg, issuer, nil, noVerifier{}, noChannels{}, nil, log)
	if err != nil {
		t.Fatal(err)
	}
	tc := token.Config{JWKSURL: kc.URL}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	reads := make(chan string, 64)
	parts := func() metricsParts {
		return metricsParts{token: tc, svc: svc, guard: &theft.Guard{}, streams: &streamSizes{names: []string{"BUS"},
			info: func(_ context.Context, name string) (uint64, int64, error) { reads <- name; return 10, 100, nil }}}
	}

	watchMetrics(ctx, nil, parts(), log)
	select {
	case <-probes:
		t.Fatal("Keycloak probed without a page")
	case name := <-reads:
		t.Fatalf("the stream %s read without a page", name)
	case <-time.After(100 * time.Millisecond):
	}

	reg := &metrics.Registry{}
	watchMetrics(ctx, reg, parts(), log)
	select {
	case <-reads:
	case <-time.After(5 * time.Second):
		t.Fatal("no stream read")
	}
	select {
	case <-probes:
	case <-time.After(5 * time.Second):
		t.Fatal("no probe of Keycloak")
	}
	var names []string
	deadline := time.Now().Add(5 * time.Second)
	var up float64
	for {
		up = 0
		names = names[:0]
		for _, f := range reg.Gather() {
			names = append(names, f.Name)
			if f.Name == "choirbus_auth_keycloak_up" {
				up = f.Samples[0].Value
			}
		}
		if (up == 1 && len(names) == 7) || time.Now().After(deadline) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	want := "choirbus_auth_logins_total choirbus_auth_login_duration_seconds choirbus_auth_credentials_live " +
		"choirbus_auth_blocked_sessions choirbus_auth_keycloak_up choirbus_auth_stream_bytes choirbus_auth_stream_limit_bytes"
	if got := strings.Join(names, " "); got != want || up != 1 {
		t.Fatalf("families %q, up %v; want %q, up 1", got, up, want)
	}
}

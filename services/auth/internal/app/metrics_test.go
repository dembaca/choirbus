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
// callout's logins, the blocked sessions and Keycloak's probe, in that order;
// without it nothing is added and nothing probes Keycloak.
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

	watchMetrics(ctx, nil, tc, svc, &theft.Guard{}, log)
	select {
	case <-probes:
		t.Fatal("Keycloak probed without a page")
	case <-time.After(100 * time.Millisecond):
	}

	reg := &metrics.Registry{}
	watchMetrics(ctx, reg, tc, svc, &theft.Guard{}, log)
	select {
	case <-probes:
	case <-time.After(5 * time.Second):
		t.Fatal("no probe of Keycloak")
	}
	var names []string
	deadline := time.Now().Add(5 * time.Second)
	var up float64
	for {
		names = names[:0]
		for _, f := range reg.Gather() {
			names = append(names, f.Name)
			if f.Name == "choirbus_auth_keycloak_up" {
				up = f.Samples[0].Value
			}
		}
		if up == 1 || time.Now().After(deadline) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	want := "choirbus_auth_logins_total choirbus_auth_login_duration_seconds choirbus_auth_credentials_live " +
		"choirbus_auth_blocked_sessions choirbus_auth_keycloak_up"
	if got := strings.Join(names, " "); got != want || up != 1 {
		t.Fatalf("families %q, up %v; want %q, up 1", got, up, want)
	}
}

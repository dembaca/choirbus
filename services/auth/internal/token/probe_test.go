package token

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// ADR-044 point 1 (choirbus_auth_keycloak_up): the probe of the signing keys'
// address says up for an answer 200 with a key, down for anything else, and
// tells of the first result and of each change only.
func TestTheProbeSaysWhetherKeycloakAnswers(t *testing.T) {
	var answer atomic.Value
	answer.Store(`{"keys":[{"kty":"RSA"}]}`)
	var status atomic.Int32
	status.Store(200)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/redirect":
			http.Redirect(w, r, "/certs", http.StatusFound)
			return
		}
		w.WriteHeader(int(status.Load()))
		_, _ = w.Write([]byte(answer.Load().(string)))
	}))
	defer srv.Close()
	var mu sync.Mutex
	var changes []bool
	p, err := NewProbe(Config{JWKSURL: srv.URL + "/certs"}, func(up bool, _ error) {
		mu.Lock()
		defer mu.Unlock()
		changes = append(changes, up)
	})
	if err != nil {
		t.Fatal(err)
	}
	if p.Up() {
		t.Fatal("up before the first probe")
	}
	ctx := context.Background()
	steps := []struct {
		status int
		body   string
		up     bool
	}{
		{200, `{"keys":[{"kty":"RSA"}]}`, true},
		{200, `{"keys":[{"kty":"RSA"}]}`, true},
		{503, `{"keys":[{"kty":"RSA"}]}`, false},
		{200, `{"keys":[]}`, false},
		{200, `not json`, false},
		{200, `{"keys":[{"kty":"EC"}]}`, true},
	}
	for i, s := range steps {
		status.Store(int32(s.status))
		answer.Store(s.body)
		err := p.Check(ctx)
		if (err == nil) != s.up || p.Up() != s.up {
			t.Fatalf("step %d: err %v, up %v, want up %v", i, err, p.Up(), s.up)
		}
	}
	mu.Lock()
	got := append([]bool(nil), changes...)
	mu.Unlock()
	if want := []bool{true, false, true}; len(got) != len(want) || got[0] != want[0] || got[1] != want[1] || got[2] != want[2] {
		t.Fatalf("changes %v, want %v", got, want)
	}

	r, err := NewProbe(Config{JWKSURL: srv.URL + "/redirect"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	if err := r.Check(ctx); err == nil || r.Up() {
		t.Fatal("a redirect counted as an answer")
	}
}

func TestTheProbeRefusesAnAddressTheVerifierRefuses(t *testing.T) {
	for _, u := range []string{"", "http://keycloak.example/certs", "https://user:pw@keycloak.example/certs"} {
		if _, err := NewProbe(Config{JWKSURL: u}, nil); err == nil {
			t.Errorf("%q taken", u)
		}
	}
}

func TestTheProbeRunsAtOnceAndUntilItsContextEnds(t *testing.T) {
	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		hits.Add(1)
		_, _ = w.Write([]byte(`{"keys":[{}]}`))
	}))
	defer srv.Close()
	p, err := NewProbe(Config{JWKSURL: srv.URL}, nil)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { p.Run(ctx, 20*time.Millisecond); close(done) }()
	deadline := time.After(5 * time.Second)
	for hits.Load() < 3 {
		select {
		case <-deadline:
			t.Fatalf("%d probes in 5 s", hits.Load())
		case <-time.After(10 * time.Millisecond):
		}
	}
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not end with its context")
	}
	if !p.Up() {
		t.Fatal("down after answers")
	}
	// a stop is no down
	if err := p.Check(ctx); !errors.Is(err, context.Canceled) || !p.Up() {
		t.Fatalf("a check on an ended context: %v, up %v", err, p.Up())
	}
}

package main

import (
	"context"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"sort"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/agentbots"
	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// wired starts wireRequests as run does, with cfg and the agents' own bots (nil: how the lab runs
// the bridge), on a NATS server of its own and a Mattermost nobody answers at. It returns the
// wiring and a stop that cancels the context and waits for every goroutine the wiring started.
func wired(t *testing.T, cfg config.Config, bots *agentbots.Bots) (requestWiring, func()) {
	t.Helper()
	srv := startNATS(t, -1)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	client := mm.New("http://127.0.0.1:1", "x")
	set := homes.Fixed("home")
	snapshot := presence.New()
	claims := newClaims(cfg, snapshot)
	attests := &presence.Attestations{Now: snapshot.ServerNow}
	agentStatus := newAgentStatus(cfg, set, log, client, bots, snapshot, claims, attests)
	var wg sync.WaitGroup
	ctx, cancel := context.WithCancel(context.Background())
	rw := wireRequests(ctx, requestDeps{cfg: cfg, log: log, nc: nc, set: set, client: client,
		accounts: &inbound.Accounts{Log: log, Deliver: cfg.Deliver + ".identity", Stream: "PRESENCE"},
		attests:  attests, snapshot: snapshot, claims: claims,
		copies: &mirror.Copies{}, bots: bots, agentStatus: agentStatus, wg: &wg})
	stop := func() {
		cancel()
		done := make(chan struct{})
		go func() { wg.Wait(); close(done) }()
		select {
		case <-done:
		case <-time.After(15 * time.Second):
			t.Error("the request wiring's goroutines did not end with the context")
		}
	}
	t.Cleanup(stop)
	return rw, stop
}

func lab(adminToken string) config.Config {
	return config.Config{ReqPrefix: "deliver.bridge.req", Deliver: "deliver.bridge", BusPrefix: "bus",
		MMURL: "http://127.0.0.1:1", MMTeam: "team", AdminToken: adminToken}
}

func pieces(rw requestWiring) []string {
	var out []string
	for name := range rw.rq.Handlers {
		out = append(out, name)
	}
	sort.Strings(out)
	return out
}

func equal(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// #346: the lab runs the bridge without the agents' own bots and with CB_BRIDGE_REQ_PREFIX set. The
// 0.105.0 bridge panicked at its start there (an assignment into the nil map the agent status returned),
// and no test started the wiring that way. Each case below starts it as the lab does, with the
// admin token absent and present: the permission, history, file and goal pieces are wired (no DM
// relay since 0.134.0: an older host's "dm" gets "not built", RT-6.47),
// nothing panics and every goroutine ends with the context.
func TestTheRequestWiringStartsWithoutAgentBotsAsTheLabRunsIt(t *testing.T) {
	for _, token := range []string{"", "admin-token"} {
		name := "admin token absent"
		if token != "" {
			name = "admin token present"
		}
		t.Run(name, func(t *testing.T) {
			rw, stop := wired(t, lab(token), nil)
			if rw.rq == nil || !rw.permissionDMs || !rw.fileCopies {
				t.Fatalf("not wired: %+v", rw)
			}
			if got, want := pieces(rw), []string{"file", "goal", "history", "permission"}; !equal(got, want) {
				t.Fatalf("pieces %v, want %v (no header piece without the agents' own bots)", got, want)
			}
			stop()
		})
	}
}

func TestTheRequestWiringWithTheAgentsOwnBotsAddsTheAgentStatusHeader(t *testing.T) {
	for _, token := range []string{"", "admin-token"} {
		rw, stop := wired(t, lab(token), &agentbots.Bots{})
		if rw.rq == nil || !rw.permissionDMs || !rw.fileCopies {
			t.Fatalf("not wired: %+v", rw)
		}
		if got, want := pieces(rw), []string{"file", "goal", "header", "history", "permission"}; !equal(got, want) {
			t.Fatalf("token %q: pieces %v, want %v", token, got, want)
		}
		stop()
	}
}

// RT-6.23 step 5: a document's get goes past the workers.
func TestTheRequestWiringGivesDocumentsTheirLane(t *testing.T) {
	rw, stop := wired(t, lab("admin-token"), nil)
	defer stop()
	ask := requests.Request{Kind: "file", Payload: []byte(`{"op":"get","id":"x","channel":"home","document":true}`)}
	if rw.rq.Lane == nil || !rw.rq.Lane.Takes(ask) {
		t.Fatalf("the documents have no lane: %+v", rw.rq.Lane)
	}
}

func TestTheRequestWiringIsOffWithoutARequestPrefix(t *testing.T) {
	cfg := lab("admin-token")
	cfg.ReqPrefix = ""
	rw, stop := wired(t, cfg, nil)
	if rw.rq != nil || rw.permissionDMs || rw.fileCopies {
		t.Fatalf("wired without a request prefix: %+v", rw)
	}
	stop() // nothing was started, so nothing to wait for
	// run hands the result to the probe: a scaffold that is off must leave the probe's interface nil,
	// or /healthz panics reading the failure of a nil handler (ay2m's read of #1029)
	h := &health{}
	h.useRequests(rw.rq)
	if h.requests != nil {
		t.Fatal("a scaffold that is off made the probe's interface non-nil")
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if w.Code != http.StatusOK || w.Body.String() != "ok\n" {
		t.Fatalf("/healthz with the scaffold off: %d %q", w.Code, w.Body.String())
	}
}

func TestTheProbeNamesTheRequestScaffoldWhenItIsOn(t *testing.T) {
	rw, stop := wired(t, lab(""), nil)
	h := &health{}
	h.useRequests(rw.rq)
	if h.requests == nil {
		t.Fatal("the probe does not know the request scaffold")
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	if w.Code != http.StatusOK {
		t.Fatalf("/healthz with the scaffold on: %d %q", w.Code, w.Body.String())
	}
	stop()
}

package main

import (
	"maps"
	"net/http"
	"slices"
	"strings"
	"sync"
	"sync/atomic"

	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// failing is a part of the bridge that is not answering while it says why. Its
// failure is no reason to stop the bridge or to fail the probe: the parts that
// carry people's posts go on.
type failing interface {
	Failure() (string, bool)
}

// health is the probe's state: a home that has been retrying one message for
// too long is counted, and another home that recovers cannot clear it — the
// probe stays 503 while any home is stuck. A part that keeps running without
// answering (the request scaffold without its NATS rights) is named in the
// body, while the probe stays 200.
type health struct {
	failed   atomic.Bool
	stuck    atomic.Int32
	requests failing                // nil while the request scaffold is off
	team     atomic.Pointer[string] // the team's near-limit note (#505), "" or nil while there is none
	// the homes whose consumer is known to miss the console answers' filter
	// (RT-6.42 step 14): named in the body, never a reason for a 503
	mu      sync.Mutex
	unnoted map[string]bool
	// the same for the console texts' filter (ADR-031)
	uncopied map[string]bool
}

// useRequests names the request scaffold in the probe. A scaffold that is off (a nil handler) stays
// a nil interface: a nil *requests.Handler in `failing` would be non-nil, and the probe would panic
// reading its failure.
func (h *health) useRequests(rq *requests.Handler) {
	if rq != nil {
		h.requests = rq
	}
}

// answersMissing is a home's FilterCheck's callback: whether its consumer
// misses the console answers' filter, as its last check that read it found.
func (h *health) answersMissing(home string, missing bool) { h.note(&h.unnoted, home, missing) }

// textsMissing is answersMissing for the console texts' filter.
func (h *health) textsMissing(home string, missing bool) { h.note(&h.uncopied, home, missing) }

// consoleMissing tells both at once: false for a home no longer read.
func (h *health) consoleMissing(home string, missing bool) {
	h.answersMissing(home, missing)
	h.textsMissing(home, missing)
}

func (h *health) note(set *map[string]bool, home string, missing bool) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if *set == nil {
		*set = map[string]bool{}
	}
	if missing {
		(*set)[home] = true
	} else {
		delete(*set, home)
	}
}

// missingLines is one line per home whose console answers are not noted, then
// one per home whose console texts are not copied, each sorted by name.
func (h *health) missingLines() string {
	h.mu.Lock()
	defer h.mu.Unlock()
	var b strings.Builder
	for _, l := range []struct {
		says  string
		homes map[string]bool
	}{{"answers not noted: ~", h.unnoted}, {"texts not copied: ~", h.uncopied}} {
		for _, home := range slices.Sorted(maps.Keys(l.homes)) {
			b.WriteString(l.says + home + "\n")
		}
	}
	return b.String()
}

// teamNote is the agentbots' watch's callback: the team's usage when it is near its limit.
func (h *health) teamNote(s string) { h.team.Store(&s) }

// stuckOn is a reader's Stuck callback. A reader reports the transition, so
// the count follows and each home counts for itself.
func (h *health) stuckOn(on bool) {
	if on {
		h.stuck.Add(1)
	} else {
		h.stuck.Add(-1)
	}
}

func (h *health) ServeHTTP(w http.ResponseWriter, _ *http.Request) {
	var b strings.Builder
	if h.failed.Load() || h.stuck.Load() > 0 {
		b.WriteString("a home fails or retries; see the log\n")
	} else {
		b.WriteString("ok\n")
	}
	// The request scaffold keeps answering nothing until the rights are
	// granted: named here, but never a reason for a 503.
	if h.requests != nil {
		if err, bad := h.requests.Failure(); bad {
			b.WriteString("requests: " + err + "\n")
		}
	}
	// Named like the requests', never a reason for a 503: a full team stops new bots, not the bridge.
	if s := h.team.Load(); s != nil && *s != "" {
		b.WriteString(*s + "\n")
	}
	// A home's consumer without the answers' or the texts' filter leaves them
	// out of Mattermost; the home's posts still go through, so never a 503.
	b.WriteString(h.missingLines())
	status := http.StatusOK
	if h.failed.Load() || h.stuck.Load() > 0 {
		status = http.StatusServiceUnavailable
	}
	w.WriteHeader(status)
	_, _ = w.Write([]byte(b.String()))
}

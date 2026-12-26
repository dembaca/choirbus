package main

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"strings"
	"sync"
	"time"

	"github.com/nats-io/nats.go"
)

// The bridge's status record (RT-6.66, ADR-044 part 2): what the console's
// Stats page shows operators of the bridge, written to
// presence.service.bridge.v1 on PRESENCE every statusEvery and at once when the
// state changes. It names no home, agent, person or host: which home is stuck
// stands in the log. The presence prefix is the default, the only one the
// bridge's credential grants.
const (
	statusSubject = "presence.service.bridge.v1"
	statusService = "bridge"
	statusEvery   = time.Minute
	statusPoll    = time.Second // how often the state is looked at, so a change is written at once
	// statusMattermostGrace is how long the connection to Mattermost may be down
	// before the record calls it a fault: a short reconnect shows none.
	statusMattermostGrace = time.Minute
)

// The record's states and the closed list of its reasons: one word each, never
// free text. failed and homes_stuck are what /healthz answers 503 for
// (health.go) and the gauges choirbus_bridge_failed and
// choirbus_bridge_homes_stuck show. mattermost is the record's own judgement of
// the gauge choirbus_bridge_connected{to="mattermost"}: the probe stays as it
// is, since a restart of the bridge mends no outage of Mattermost.
const (
	statusOK    = "ok"
	statusFault = "fault"

	statusReasonNone       = "none"        // ok
	statusReasonFailed     = "failed"      // a part the bridge cannot run without stopped (health.failed)
	statusReasonMattermost = "mattermost"  // no connection to Mattermost for statusMattermostGrace
	statusReasonStuck      = "homes_stuck" // a home has been retrying for too long or its reader stopped
)

// statusRecord is the record's body, in the order of its fields. Its two
// numbers are the gauges choirbus_bridge_oldest_undelivered_seconds, in whole
// seconds, and choirbus_bridge_homes_stuck.
type statusRecord struct {
	V                    int    `json:"v"`
	Service              string `json:"service"`
	Iat                  int64  `json:"iat"`
	Every                int64  `json:"every"`
	Started              int64  `json:"started"`
	State                string `json:"state"`
	Since                int64  `json:"since"`
	Reason               string `json:"reason"`
	OldestUndeliveredSec int64  `json:"oldest_undelivered_sec"`
	HomesStuck           int64  `json:"homes_stuck"`
}

// reason is the record's reason at now: a stopped part comes before a lost
// Mattermost, and that before a stuck home, since Mattermost explains the stuck
// homes and not the other way round. It notes when the connection to
// Mattermost was first seen down (w.down), and forgets it once it is up.
func (w *statusWriter) reason(now time.Time) string {
	switch up := w.mattermost(); {
	case up:
		w.down = time.Time{}
	case w.down.IsZero():
		w.down = now
	}
	switch {
	case w.health.failed.Load():
		return statusReasonFailed
	case !w.down.IsZero() && now.Sub(w.down) >= statusMattermostGrace:
		return statusReasonMattermost
	case w.health.stuck.Load() > 0:
		return statusReasonStuck
	}
	return statusReasonNone
}

// undeliveredAge is the age of the oldest bus post not yet in Mattermost at
// now, 0 with none: the gauge's value and the record's.
func undeliveredAge(oldest func() (time.Time, bool), now time.Time) float64 {
	if since, ok := oldest(); ok {
		return max(0, now.Sub(since).Seconds())
	}
	return 0
}

// statusWriter writes the record. A publish that fails, refused because an
// older login service gave the credential no right to it or for want of a
// connection, is logged once per process and never again; the writer goes on
// at its interval, so a newer login service needs no restart of the bridge
// (the credential is renewed within the hour). It runs in a goroutine of its
// own: no home's reader and no post waits for it.
type statusWriter struct {
	started    time.Time
	now        func() time.Time
	health     *health
	mattermost func() bool                             // whether the connection to Mattermost is up
	oldest     func() (time.Time, bool)                // the oldest undelivered post's start
	publish    func(subject string, body []byte) error // nil error: the server took it
	log        *slog.Logger

	last   string    // the reason last written, "" before the first
	down   time.Time // when Mattermost was first seen down, zero while it is up
	since  time.Time // the last change of state
	sent   time.Time // the last publish tried
	failed sync.Once
}

// record is the record at now for reason; since moves only when the state
// changes (ok to fault or back), never with the reason alone. A fault that
// begins with a lost Mattermost began when the connection went, not when the
// grace ended.
func (w *statusWriter) record(now time.Time, reason string) statusRecord {
	state := func(r string) string {
		if r == statusReasonNone {
			return statusOK
		}
		return statusFault
	}
	if w.last == "" || state(w.last) != state(reason) {
		w.since = now
		if reason == statusReasonMattermost {
			w.since = w.down
		}
	}
	w.last = reason
	return statusRecord{V: 1, Service: statusService, Iat: now.Unix(), Every: int64(statusEvery / time.Second),
		Started: w.started.Unix(), State: state(reason), Since: w.since.Unix(), Reason: reason,
		OldestUndeliveredSec: int64(undeliveredAge(w.oldest, now)), HomesStuck: int64(w.health.stuck.Load())}
}

// tick writes the record when the reason changed, or when the interval has
// passed and always is set.
func (w *statusWriter) tick(always bool) {
	now := w.now()
	reason := w.reason(now)
	if reason == w.last && (!always || now.Sub(w.sent) < statusEvery) {
		return
	}
	body, err := json.Marshal(w.record(now, reason))
	if err == nil {
		w.sent = now
		err = w.publish(statusSubject, body)
	}
	if err != nil {
		w.failed.Do(func() {
			w.log.Warn("bridge: the status record was not published; not logged again, the bridge goes on",
				"subject", statusSubject, "error", err)
		})
	}
}

// run looks at the state every poll until ctx ends, then writes a change it
// has not written yet: a part that stopped ends the bridge, and its record
// says so before the supervisor starts it again.
func (w *statusWriter) run(ctx context.Context, poll time.Duration) {
	t := time.NewTicker(poll)
	defer t.Stop()
	for {
		w.tick(true)
		select {
		case <-ctx.Done():
			w.tick(false)
			return
		case <-t.C:
		}
	}
}

// statusRefused says whether err is the server's refusal of a publish of the
// status record: the writer logs that once, so the connection's error log
// leaves it out (connect).
func statusRefused(err error) bool {
	return errors.Is(err, nats.ErrPermissionViolation) && strings.Contains(err.Error(), `"`+statusSubject+`"`)
}

package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
)

// The login service's status record (RT-6.66, ADR-044 part 2): what the
// console's Stats page shows operators of this service, written to
// <presence>.service.auth.v1 on PRESENCE every statusEvery and at once when the
// state changes. It names no home, agent, person, login or host.
const (
	statusService = "auth"
	statusEvery   = time.Minute
	statusPoll    = time.Second     // how often the state is looked at, so a change is written at once
	statusTimeout = 5 * time.Second // one publish with its flush
)

// The record's states and the closed list of its reasons: one word each, never
// free text. They come from the check the service already has, the minute's
// probe of Keycloak (token.Probe); the record makes no judgement of its own.
const (
	statusOK    = "ok"
	statusFault = "fault"

	statusReasonNone     = "none"     // ok
	statusReasonKeycloak = "keycloak" // Keycloak did not answer the last probe of the signing keys
)

// statusRecord is the record's body, in the order of its fields. logins_1h are
// the credentials issued in the last hour, refused_1h the requests refused or
// left unanswered in it (callout.Service.LastHour).
type statusRecord struct {
	V         int    `json:"v"`
	Service   string `json:"service"`
	Iat       int64  `json:"iat"`
	Every     int64  `json:"every"`
	Started   int64  `json:"started"`
	State     string `json:"state"`
	Since     int64  `json:"since"`
	Reason    string `json:"reason"`
	Logins1h  int64  `json:"logins_1h"`
	Refused1h int64  `json:"refused_1h"`
}

// statusWriter writes the record. A publish that fails, refused by a server
// whose configuration lacks the right or for want of a connection, is logged
// once per process and never again; the writer goes on at its interval, so a
// configuration reload that grants the right needs no restart. It runs beside
// the logins and shares nothing with them but the connection: no login waits
// for it or fails with it.
type statusWriter struct {
	subject  string
	started  time.Time
	now      func() time.Time
	reason   func() (reason string, known bool)                           // the state now; unknown before the first probe
	lastHour func(now time.Time) (logins, refused int64)                  // the record's two numbers
	publish  func(ctx context.Context, subject string, body []byte) error // nil error: the server took it
	log      *slog.Logger

	last   string    // the reason last seen, "" before the first
	since  time.Time // the last change of state
	sent   time.Time // the last publish tried
	failed sync.Once
}

// record is the record at now for reason; since moves only when the state
// changes (ok to fault or back), never with the reason alone.
func (w *statusWriter) record(now time.Time, reason string) statusRecord {
	state := func(r string) string {
		if r == statusReasonNone {
			return statusOK
		}
		return statusFault
	}
	if w.last == "" || state(w.last) != state(reason) {
		w.since = now
	}
	w.last = reason
	logins, refused := w.lastHour(now)
	return statusRecord{V: 1, Service: statusService, Iat: now.Unix(), Every: int64(statusEvery / time.Second),
		Started: w.started.Unix(), State: state(reason), Since: w.since.Unix(), Reason: reason,
		Logins1h: logins, Refused1h: refused}
}

// tick writes the record when the reason changed or the interval has passed;
// nothing while the state is not known yet.
func (w *statusWriter) tick(ctx context.Context) {
	reason, known := w.reason()
	now := w.now()
	if !known || (reason == w.last && now.Sub(w.sent) < statusEvery) {
		return
	}
	body, err := json.Marshal(w.record(now, reason))
	if err == nil {
		w.sent = now
		pctx, cancel := context.WithTimeout(ctx, statusTimeout)
		err = w.publish(pctx, w.subject, body)
		cancel()
	}
	if err != nil && ctx.Err() == nil {
		w.failed.Do(func() {
			w.log.Warn("status record", "event", "the status record was not published; not logged again, the service goes on",
				"subject", w.subject, "reason", err.Error())
		})
	}
}

// run looks at the state every poll until ctx ends.
func (w *statusWriter) run(ctx context.Context, poll time.Duration) {
	t := time.NewTicker(poll)
	defer t.Stop()
	for ctx.Err() == nil {
		w.tick(ctx)
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
	}
}

// statusRefused says whether err is the server's refusal of a publish on the
// status record's subject: the writer logs that once, so the connection's error
// log leaves it out (connectOptions).
func statusRefused(err error, subject string) bool {
	return errors.Is(err, nats.ErrPermissionViolation) && strings.Contains(err.Error(), `"`+subject+`"`)
}

// confirmedPublish publishes on nc and waits for the server's answer to a
// flush: the server names a refused publish (a missing right) before it answers
// the flush, and the client keeps it as the connection's last error. The stream
// acknowledges nothing (no_ack), so this is the only word of a refusal.
func confirmedPublish(nc *nats.Conn) func(context.Context, string, []byte) error {
	return func(ctx context.Context, subject string, body []byte) error {
		before := nc.LastError()
		if err := nc.Publish(subject, body); err != nil {
			return err
		}
		if err := nc.FlushWithContext(ctx); err != nil {
			return fmt.Errorf("not confirmed: %w", err)
		}
		if after := nc.LastError(); after != nil && after != before && statusRefused(after, subject) {
			return fmt.Errorf("refused: %w", after)
		}
		return nil
	}
}

// statusSubject is the login service's status record's subject.
func statusSubject(presence string) string {
	return consumers.ServiceStatusSubject(presence, statusService)
}

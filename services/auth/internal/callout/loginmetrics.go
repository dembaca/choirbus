package callout

import (
	"errors"
	"strconv"
	"sync"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/metrics"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// What a login request came to (choirbus_auth_logins_total's `result`,
// ADR-044 point 1).
const (
	resultIssued     = "issued"
	resultRefused    = "refused"
	resultUnanswered = "unanswered" // handle returned without an answer: the server times the request out
)

// The `reason` of a refusal, from the error by errors.Is; "none" for an issue.
// An unanswered request has no refusal: its reason is always "other".
const (
	reasonNone  = "none"
	reasonOther = "other"
)

// refusalReasons is the fixed list of a refusal's reasons, in the page's order.
var refusalReasons = []string{"token", "not_member", "no_home", "copied_session", "brake", "rate_limited", "directory", reasonOther}

// loginBuckets are the upper bounds of choirbus_auth_login_duration_seconds:
// a login answers within the callout's timeout (DefaultTimeout 1.5 s, at most
// MaxRequestTimeout 1.8 s), so the bounds are fine below it and two above it
// catch a request that waited for a free slot.
var loginBuckets = []float64{0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 1.5, 2.5, 5, 10}

// loginReason is the `reason` of a refusal's error; nil is "none". A token
// refused is token.ErrRefused; a directory that could not be read or written is
// token.ErrDirectory, or directory.ErrFailed where the error reaches handle
// from the directory as it is (the identity record's guard).
func loginReason(err error) string {
	switch {
	case err == nil:
		return reasonNone
	case errors.Is(err, token.ErrRefused):
		return "token"
	case errors.Is(err, ErrNotMember):
		return "not_member"
	case errors.Is(err, ErrNoHome):
		return "no_home"
	case errors.Is(err, ErrCopiedUse):
		return "copied_session"
	case errors.Is(err, ErrStopped):
		return "brake"
	case errors.Is(err, ErrTooMany):
		return "rate_limited"
	case errors.Is(err, token.ErrDirectory), errors.Is(err, directory.ErrFailed):
		return "directory"
	}
	return reasonOther
}

// liveSweep is how often at most an issue drops the expired agents, so the
// map stays bounded when nobody scrapes the page.
const liveSweep = time.Minute

// loginStats counts the logins and keeps the agents whose last credential has
// not expired, by name, in memory only: the page shows their number, never a
// name (ADR-044 point 1). The zero value is ready; a restart starts it empty.
type loginStats struct {
	mu      sync.Mutex
	issued  float64
	refused [8]float64 // by refusalReasons' index
	silent  float64    // unanswered
	buckets [12]float64
	sum     float64
	count   float64
	live    map[string]time.Time // agent -> its last credential's expiry
	swept   time.Time
	hour    hourWindow // the same increments, for the status record (RT-6.66)
}

// hourWindow counts the last hour's logins in 60 buckets of a minute each, from
// the increments that feed choirbus_auth_logins_total: the status record's two
// numbers (RT-6.66, ADR-044 part 2). A bucket is reused once its minute is an
// hour old, so the sum covers the running minute and the 59 before it.
type hourWindow struct {
	minute  [60]int64 // the minute (unix time / 60) each bucket counts
	issued  [60]int64
	refused [60]int64 // refused or unanswered
}

// add counts one request at now: an issued credential, or one refused or unanswered.
func (w *hourWindow) add(now time.Time, issued bool) {
	m := now.Unix() / 60
	i := int(((m % 60) + 60) % 60)
	if w.minute[i] != m {
		w.minute[i], w.issued[i], w.refused[i] = m, 0, 0
	}
	if issued {
		w.issued[i]++
	} else {
		w.refused[i]++
	}
}

// sum is the window's two counts at now.
func (w *hourWindow) sum(now time.Time) (issued, refused int64) {
	m := now.Unix() / 60
	for i := range w.minute {
		if age := m - w.minute[i]; age >= 0 && age < 60 {
			issued += w.issued[i]
			refused += w.refused[i]
		}
	}
	return issued, refused
}

// login counts one request: its result, the reason from err, and how long it
// took.
func (l *loginStats) login(result string, err error, took time.Duration) {
	secs := took.Seconds()
	l.mu.Lock()
	defer l.mu.Unlock()
	l.hour.add(time.Now(), result == resultIssued)
	switch result {
	case resultIssued:
		l.issued++
	case resultRefused:
		l.refused[reasonIndex(loginReason(err))]++
	default:
		l.silent++
	}
	for i, le := range loginBuckets {
		if secs <= le {
			l.buckets[i]++
		}
	}
	l.sum += secs
	l.count++
}

// dropped counts a request Serve dropped for want of a free slot as
// unanswered, without a duration: it was never answered nor timed.
func (l *loginStats) dropped() {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.silent++
	l.hour.add(time.Now(), false)
}

// reasonIndex is reason's place in refusalReasons; "other" for one not there.
func reasonIndex(reason string) int {
	for i, r := range refusalReasons {
		if r == reason {
			return i
		}
	}
	return len(refusalReasons) - 1
}

// credential notes that agent got a credential valid until exp; "" is no agent
// (a person's or the bridge's credential).
func (l *loginStats) credential(agent string, exp, now time.Time) {
	if agent == "" {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.live == nil {
		l.live = map[string]time.Time{}
	}
	l.live[agent] = exp
	if now.Sub(l.swept) >= liveSweep {
		l.sweep(now)
	}
}

// sweep drops the agents whose credential has expired; l.mu is held.
func (l *loginStats) sweep(now time.Time) {
	for a, exp := range l.live {
		if !now.Before(exp) {
			delete(l.live, a)
		}
	}
	l.swept = now
}

// families is the page's part of the logins: every result and reason that can
// occur, at 0 until counted, so a rate over them works from the start.
func (l *loginStats) families(now time.Time) []metrics.Family {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.sweep(now)
	logins := []metrics.Sample{loginSample(resultIssued, reasonNone, l.issued)}
	for i, r := range refusalReasons {
		logins = append(logins, loginSample(resultRefused, r, l.refused[i]))
	}
	logins = append(logins, loginSample(resultUnanswered, reasonOther, l.silent))
	var dur []metrics.Sample
	for i, le := range loginBuckets {
		dur = append(dur, metrics.Sample{Suffix: "_bucket", Labels: []metrics.Label{{Name: "le", Value: strconv.FormatFloat(le, 'g', -1, 64)}}, Value: l.buckets[i]})
	}
	dur = append(dur,
		metrics.Sample{Suffix: "_bucket", Labels: []metrics.Label{{Name: "le", Value: "+Inf"}}, Value: l.count},
		metrics.Sample{Suffix: "_sum", Value: l.sum},
		metrics.Sample{Suffix: "_count", Value: l.count})
	return []metrics.Family{
		{Name: "choirbus_auth_logins_total", Type: "counter", Samples: logins,
			Help: "Login requests the auth callout answered or dropped, by result (issued, refused, unanswered) and reason."},
		{Name: "choirbus_auth_login_duration_seconds", Type: "histogram", Samples: dur,
			Help: "Time from reading a login request to its answer."},
		metrics.Gauge("choirbus_auth_credentials_live",
			"Agents whose last credential has not expired (15 minutes each); counted since the service's start.",
			float64(len(l.live))),
	}
}

func loginSample(result, reason string, v float64) metrics.Sample {
	return metrics.Sample{Labels: []metrics.Label{{Name: "result", Value: result}, {Name: "reason", Value: reason}}, Value: v}
}

// agentOf is the agent an issue's log attributes name ("agent"), "" for the
// bridge's credential and for a person's, which names none.
func agentOf(who []any) string {
	for i := 0; i+1 < len(who); i += 2 {
		if k, _ := who[i].(string); k == "agent" {
			if a, _ := who[i+1].(string); a != bridgeName {
				return a
			}
			return ""
		}
	}
	return ""
}

// MetricFamilies is the auth callout's part of the metrics page
// (choirbus_auth_logins_total, choirbus_auth_login_duration_seconds,
// choirbus_auth_credentials_live; ADR-044 point 1).
func (s *Service) MetricFamilies() []metrics.Family {
	return s.stats.families(s.now())
}

// LastHour is the status record's two numbers (RT-6.66): the credentials issued
// in the last hour, and the requests refused or left unanswered in it, from the
// increments of choirbus_auth_logins_total. A restart starts both at 0.
func (s *Service) LastHour(now time.Time) (logins, refused int64) {
	s.stats.mu.Lock()
	defer s.stats.mu.Unlock()
	return s.stats.hour.sum(now)
}

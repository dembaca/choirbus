package callout

// The login service's metrics page, its auth callout part (ADR-044 point 1):
// choirbus_auth_logins_total by result and reason, the duration histogram and
// the live agents, counted in handle; no label names a person, an agent or a
// home.

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"testing"
	"time"

	gojwt "github.com/golang-jwt/jwt/v5"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nkeys"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/metrics"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

func page(t *testing.T, fams []metrics.Family) string {
	t.Helper()
	var b strings.Builder
	if err := metrics.Write(&b, fams); err != nil {
		t.Fatal(err)
	}
	return b.String()
}

// A fresh service writes every result and reason that can occur at 0, so a
// rate over them works from the start; the exact text is pinned.
func TestTheLoginPageStartsWithEverySeriesAtZero(t *testing.T) {
	var l loginStats
	want := `# HELP choirbus_auth_logins_total Login requests the auth callout answered or dropped, by result (issued, refused, unanswered) and reason.
# TYPE choirbus_auth_logins_total counter
choirbus_auth_logins_total{result="issued",reason="none"} 0
choirbus_auth_logins_total{result="refused",reason="token"} 0
choirbus_auth_logins_total{result="refused",reason="not_member"} 0
choirbus_auth_logins_total{result="refused",reason="no_home"} 0
choirbus_auth_logins_total{result="refused",reason="copied_session"} 0
choirbus_auth_logins_total{result="refused",reason="brake"} 0
choirbus_auth_logins_total{result="refused",reason="rate_limited"} 0
choirbus_auth_logins_total{result="refused",reason="directory"} 0
choirbus_auth_logins_total{result="refused",reason="other"} 0
choirbus_auth_logins_total{result="unanswered",reason="other"} 0
# HELP choirbus_auth_login_duration_seconds Time from reading a login request to its answer.
# TYPE choirbus_auth_login_duration_seconds histogram
choirbus_auth_login_duration_seconds_bucket{le="0.005"} 0
choirbus_auth_login_duration_seconds_bucket{le="0.01"} 0
choirbus_auth_login_duration_seconds_bucket{le="0.025"} 0
choirbus_auth_login_duration_seconds_bucket{le="0.05"} 0
choirbus_auth_login_duration_seconds_bucket{le="0.1"} 0
choirbus_auth_login_duration_seconds_bucket{le="0.25"} 0
choirbus_auth_login_duration_seconds_bucket{le="0.5"} 0
choirbus_auth_login_duration_seconds_bucket{le="1"} 0
choirbus_auth_login_duration_seconds_bucket{le="1.5"} 0
choirbus_auth_login_duration_seconds_bucket{le="2.5"} 0
choirbus_auth_login_duration_seconds_bucket{le="5"} 0
choirbus_auth_login_duration_seconds_bucket{le="10"} 0
choirbus_auth_login_duration_seconds_bucket{le="+Inf"} 0
choirbus_auth_login_duration_seconds_sum 0
choirbus_auth_login_duration_seconds_count 0
# HELP choirbus_auth_credentials_live Agents whose last credential has not expired (15 minutes each); counted since the service's start.
# TYPE choirbus_auth_credentials_live gauge
choirbus_auth_credentials_live 0
`
	if got := page(t, l.families(time.Now())); got != want {
		t.Fatalf("page:\n%s\nwant:\n%s", got, want)
	}
}

// The histogram is cumulative, its +Inf bucket the count; a reason not in the
// list counts as other; an unanswered request always has the reason other.
func TestTheLoginCountsAndTheHistogram(t *testing.T) {
	var l loginStats
	l.login(resultIssued, nil, 3*time.Millisecond)
	l.login(resultRefused, token.ErrExpired, 200*time.Millisecond)
	l.login(resultRefused, errors.New("something new"), 2*time.Second)
	l.login(resultUnanswered, token.ErrExpired, 20*time.Second)
	got := page(t, l.families(time.Now()))
	for _, line := range []string{
		`choirbus_auth_logins_total{result="issued",reason="none"} 1`,
		`choirbus_auth_logins_total{result="refused",reason="token"} 1`,
		`choirbus_auth_logins_total{result="refused",reason="other"} 1`,
		`choirbus_auth_logins_total{result="unanswered",reason="other"} 1`,
		`choirbus_auth_login_duration_seconds_bucket{le="0.005"} 1`,
		`choirbus_auth_login_duration_seconds_bucket{le="0.1"} 1`,
		`choirbus_auth_login_duration_seconds_bucket{le="0.25"} 2`,
		`choirbus_auth_login_duration_seconds_bucket{le="1.5"} 2`,
		`choirbus_auth_login_duration_seconds_bucket{le="2.5"} 3`,
		`choirbus_auth_login_duration_seconds_bucket{le="10"} 3`,
		`choirbus_auth_login_duration_seconds_bucket{le="+Inf"} 4`,
		`choirbus_auth_login_duration_seconds_sum 22.203`,
		`choirbus_auth_login_duration_seconds_count 4`,
	} {
		if !strings.Contains(got, line+"\n") {
			t.Errorf("no line %q in:\n%s", line, got)
		}
	}
}

// Each reason from its sentinel, wrapped as the callout wraps it.
func TestTheReasonComesFromTheSentinel(t *testing.T) {
	for err, want := range map[error]string{
		nil:               "none",
		token.ErrInvalid:  "token",
		token.ErrExpired:  "token",
		token.ErrAudience: "token",
		ErrNotMember:      "not_member",
		ErrNoHome:         "no_home",
		ErrCopiedUse:      "copied_session",
		ErrStopped:        "brake",
		ErrTooMany:        "rate_limited",
		fmt.Errorf("%w: anchor: %v", token.ErrDirectory, errors.New("kv down")):                           "directory",
		fmt.Errorf("identity record: %w", fmt.Errorf("%w: %w", directory.ErrFailed, directory.ErrBadKey)): "directory",
		ErrRequest:                     "other",
		ErrNoNkey:                      "other",
		context.DeadlineExceeded:       "other",
		errors.New("user JWT invalid"): "other",
	} {
		if got := loginReason(err); got != want {
			t.Errorf("%v: %q, want %q", err, got, want)
		}
	}
}

// choirbus_auth_credentials_live: an agent counts once, however often it logs
// in, until its last credential expires; the bridge and a person count never;
// the names stay in memory.
func TestLiveAgentsCountUntilTheirLastCredentialExpires(t *testing.T) {
	var l loginStats
	t0 := time.Date(2026, 12, 26, 9, 0, 0, 0, time.UTC)
	live := func(at time.Time) float64 {
		t.Helper()
		for _, f := range l.families(at) {
			if f.Name == "choirbus_auth_credentials_live" {
				return f.Samples[0].Value
			}
		}
		t.Fatal("no live gauge")
		return -1
	}
	l.credential("agent-a", t0.Add(Lifetime), t0)
	l.credential("agent-b", t0.Add(Lifetime), t0)
	l.credential("agent-a", t0.Add(10*time.Minute+Lifetime), t0.Add(10*time.Minute)) // a renewal
	l.credential("", t0.Add(Lifetime), t0)
	if n := live(t0.Add(time.Minute)); n != 2 {
		t.Fatalf("live %v, want 2", n)
	}
	if n := live(t0.Add(Lifetime)); n != 1 {
		t.Fatalf("at b's expiry: %v, want 1 (a renewed)", n)
	}
	if n := live(t0.Add(10*time.Minute + Lifetime)); n != 0 {
		t.Fatalf("after a's expiry: %v, want 0", n)
	}
	// an issue sweeps too, at most once a minute, so the map stays bounded unscraped
	l.credential("agent-c", t0.Add(time.Hour+Lifetime), t0.Add(time.Hour))
	l.mu.Lock()
	n := len(l.live)
	l.mu.Unlock()
	if n != 1 {
		t.Fatalf("held %d names, want 1", n)
	}
	for who, want := range map[string][]any{
		"agent-x": {"host_nkey", "U", "agent", "agent-x", "channels", []string{"home"}},
		"":        {"bridge_nkey", "U", "agent", bridgeName},
	} {
		if got := agentOf(want); got != who {
			t.Errorf("agentOf %v: %q", want, got)
		}
	}
	if got := agentOf([]any{"path", "person", "person", "ann"}); got != "" {
		t.Errorf("a person counted as %q", got)
	}
}

// Through the real server: handle counts an issue, the refusals by reason and a
// request it cannot read, and the agent that got a credential is live.
func TestHandleCountsEachLogin(t *testing.T) {
	l := newLab(t)
	if _, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "home"}, nil); err != nil {
		t.Fatal(err)
	}
	expired := l.realm.Token("alice", func(c gojwt.MapClaims) { c["exp"] = time.Now().Add(-time.Hour).Unix() })
	if _, err := l.connect("alice", expired, Hello{Home: "home"}, nil); err == nil {
		t.Fatal("an expired token connected")
	}
	outside := l.realm.Token("alice", func(c gojwt.MapClaims) { c["groups"] = []string{"other"} })
	if _, err := l.connect("alice", outside, Hello{Home: "home"}, nil); err == nil {
		t.Fatal("a token outside the member group connected")
	}
	if _, err := l.connect("alice", l.realm.Token("alice", nil), Hello{Home: "nohome"}, nil); err == nil {
		t.Fatal("a login without a home connected")
	}
	l.svc.handle(context.Background(), &nats.Msg{Data: []byte("not a request")}) // the lab's server encrypts; this is plain
	l.settle()
	got := page(t, l.svc.MetricFamilies())
	for _, line := range []string{
		`choirbus_auth_logins_total{result="issued",reason="none"} 1`,
		`choirbus_auth_logins_total{result="refused",reason="token"} 1`,
		`choirbus_auth_logins_total{result="refused",reason="not_member"} 1`,
		`choirbus_auth_logins_total{result="refused",reason="no_home"} 1`,
		`choirbus_auth_logins_total{result="unanswered",reason="other"} 1`,
		`choirbus_auth_login_duration_seconds_count 5`,
		`choirbus_auth_credentials_live 1`,
	} {
		if !strings.Contains(got, line+"\n") {
			t.Errorf("no line %q in:\n%s", line, got)
		}
	}
	if strings.Contains(got, "alice") || strings.Contains(got, "agent-") || strings.Contains(got, `"home"`) {
		t.Fatalf("the page names a person, an agent or a home:\n%s", got)
	}
}

// dropService is a service whose every slot (MaxPending) is taken, with the
// request timeout timeout.
func dropService(t *testing.T, timeout time.Duration) *Service {
	t.Helper()
	issuer, _ := nkeys.CreateAccount()
	s, err := New(Config{Account: "BUS", MemberGroup: testrealm.MemberGroup, Timeout: timeout, Limit: Limit{Off: true}}.WithDefaults(),
		issuer, nil, &failingVerifier{err: token.ErrInvalid}, testrealm.NewChat("alice"), nil, slog.New(slog.DiscardHandler))
	if err != nil {
		t.Fatal(err)
	}
	for range MaxPending {
		s.pending <- struct{}{}
	}
	return s
}

// unansweredAndCount reads the unanswered counter and the histogram's count.
func unansweredAndCount(t *testing.T, s *Service) (unanswered, count float64) {
	t.Helper()
	for _, f := range s.MetricFamilies() {
		for _, smp := range f.Samples {
			switch {
			case f.Name == "choirbus_auth_logins_total" && smp.Labels[0].Value == resultUnanswered:
				unanswered = smp.Value
			case f.Name == "choirbus_auth_login_duration_seconds" && smp.Suffix == "_count":
				count = smp.Value
			}
		}
	}
	return unanswered, count
}

// The reviewer's point on #1681: a request Serve drops because no slot frees
// within its timeout counts once as unanswered (reason other), without a
// duration in the histogram.
func TestARequestDroppedUnderLoadCountsAsUnansweredWithoutADuration(t *testing.T) {
	s := dropService(t, 50*time.Millisecond)
	s.bg.add()
	s.serveOne(context.Background(), &nats.Msg{Data: []byte("x")})
	if u, n := unansweredAndCount(t, s); u != 1 || n != 0 {
		t.Fatalf("unanswered %v, histogram count %v; want 1 and 0", u, n)
	}
	if !strings.Contains(page(t, s.MetricFamilies()), `choirbus_auth_logins_total{result="unanswered",reason="other"} 1`+"\n") {
		t.Fatal("the drop is not unanswered/other")
	}
}

// A request not answered because the service stops is no drop: neither the
// stop before the timeout nor a stop the timeout meets in the same instant
// counts.
func TestARequestNotAnsweredBecauseTheServiceStopsIsNotCounted(t *testing.T) {
	s := dropService(t, time.Second)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	s.bg.add()
	go func() { s.serveOne(ctx, &nats.Msg{Data: []byte("x")}); close(done) }()
	time.Sleep(20 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("serveOne did not end with the stop")
	}
	// the timeout and the stop both ready: whichever the select takes, nothing counts
	quick := dropService(t, time.Nanosecond)
	for range 50 {
		quick.bg.add()
		quick.serveOne(ctx, &nats.Msg{Data: []byte("x")})
	}
	for _, x := range []*Service{s, quick} {
		if u, n := unansweredAndCount(t, x); u != 0 || n != 0 {
			t.Fatalf("unanswered %v, histogram count %v after a stop; want 0 and 0", u, n)
		}
	}
	<-s.bg.idle()
}

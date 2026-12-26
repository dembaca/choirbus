package callout

import (
	"errors"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// RT-6.66: the status record's two numbers cover the running minute and the 59 before it, and a
// bucket an hour old is reused, not added to.
func TestTheHourWindowForgetsWhatIsAnHourOld(t *testing.T) {
	var w hourWindow
	t0 := time.Unix(1800000000, 0).Truncate(time.Minute)
	if i, r := w.sum(t0); i != 0 || r != 0 {
		t.Fatalf("an empty window: %d, %d", i, r)
	}
	w.add(t0, true)
	w.add(t0.Add(59*time.Second), false)
	w.add(t0.Add(30*time.Minute), true)
	for at, want := range map[time.Duration][2]int64{
		0: {1, 1}, 30 * time.Minute: {2, 1}, 59*time.Minute + 59*time.Second: {2, 1},
		60 * time.Minute: {1, 0}, 89 * time.Minute: {1, 0}, 90 * time.Minute: {0, 0}, 48 * time.Hour: {0, 0},
	} {
		if i, r := w.sum(t0.Add(at)); i != want[0] || r != want[1] {
			t.Errorf("after %s: %d issued, %d refused; want %v", at, i, r, want)
		}
	}
	// the same bucket an hour later starts anew
	w.add(t0.Add(time.Hour), false)
	if i, r := w.sum(t0.Add(time.Hour)); i != 1 || r != 1 {
		t.Fatalf("an hour on: %d issued, %d refused; want 1 (of minute 30) and 1", i, r)
	}
}

// RT-6.66: the window is fed by the increments of choirbus_auth_logins_total: an issue counts as
// a login, a refusal and an unanswered or dropped request as refused.
func TestTheLastHourCountsWhatThePageCounts(t *testing.T) {
	s := &Service{}
	s.stats.login(resultIssued, nil, time.Millisecond)
	s.stats.login(resultIssued, nil, time.Millisecond)
	s.stats.login(resultRefused, token.ErrExpired, time.Millisecond)
	s.stats.login(resultUnanswered, errors.New("not signed"), time.Millisecond)
	s.stats.dropped()
	now := time.Now()
	if logins, refused := s.LastHour(now); logins != 2 || refused != 3 {
		t.Fatalf("%d logins, %d refused; want 2 and 3", logins, refused)
	}
	if s.stats.issued != 2 || s.stats.refused[reasonIndex("token")] != 1 || s.stats.silent != 2 {
		t.Fatalf("the page's counts: %+v", s.stats.refused)
	}
	if logins, refused := s.LastHour(now.Add(61 * time.Minute)); logins != 0 || refused != 0 {
		t.Fatalf("an hour on: %d, %d", logins, refused)
	}
}

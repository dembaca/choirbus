package presence

import (
	"slices"
	"testing"
	"time"
)

var t0 = time.Date(2026, 11, 27, 10, 0, 0, 0, time.UTC)

func fresh(snap *Snapshot, at time.Time, names ...string) {
	for _, n := range names {
		snap.Observed(n, "owner", "", Online, at)
	}
}

// holderIs checks the holder of channel against want.
func holderIs(t *testing.T, c *Claims, channel string, snap *Snapshot, window time.Duration, member func(ch, name string) bool, want string) {
	t.Helper()
	if got := c.Holder(channel, snap, window, member); got != want {
		t.Fatalf("holder %q, want %q", got, want)
	}
}

func TestClaimsHolderIsTheFirstFreshClaimant(t *testing.T) {
	c := &Claims{Clock: func() time.Time { return t0 }}
	if c.Read() {
		t.Fatal("claims read before they were")
	}
	holderIs(t, c, "home", New(), time.Minute, nil, "")
	if !c.Now().IsZero() {
		t.Fatal("a time known before the claims were read")
	}
	c.Begin()
	c.Observed("home", "b", 2, t0.Add(-2*time.Hour))
	c.Observed("home", "a", 1, t0.Add(-3*time.Hour))
	c.Observed("home", "old", 3, t0.Add(-25*time.Hour)) // older than ClaimKeep
	c.Observed("other", "c", 4, t0.Add(-time.Hour))
	c.Seed(t0)
	if c.Read() {
		t.Fatal("read before Commit")
	}
	c.Commit()
	if !c.Read() || !c.Now().Equal(t0) {
		t.Fatalf("read %v now %v", c.Read(), c.Now())
	}
	if got := c.Claimants("home"); !slices.Equal(got, []string{"a", "b"}) {
		t.Fatalf("claimants %v", got)
	}
	snap := New()
	fresh(snap, t0, "a", "b", "old")
	holderIs(t, c, "home", snap, 90*time.Second, nil, "a")
	// the first claimant not fresh: the next one
	snap.Observed("a", "owner", "", Online, t0.Add(-time.Hour))
	holderIs(t, c, "home", snap, 90*time.Second, nil, "b")
	snap.Observed("a", "owner", "", Bye, t0)
	holderIs(t, c, "home", snap, 90*time.Second, nil, "b")
	// membership
	fresh(snap, t0, "a")
	member := func(ch, name string) bool { return name != "a" }
	holderIs(t, c, "home", snap, 90*time.Second, member, "b")
	holderIs(t, c, "none", snap, 90*time.Second, nil, "")
}

func TestClaimsOrderByTimeThenSequenceAndNewestWins(t *testing.T) {
	c := &Claims{Clock: func() time.Time { return t0 }}
	c.Begin()
	c.Observed("home", "x", 5, t0.Add(-time.Hour))
	c.Observed("home", "y", 4, t0.Add(-time.Hour))   // same time, lower sequence first
	c.Observed("home", "x", 1, t0.Add(-2*time.Hour)) // older than the one kept: ignored
	c.Seed(t0)
	c.Commit()
	snap := New()
	fresh(snap, t0, "x", "y")
	if got := c.Holder("home", snap, time.Minute, nil); got != "y" {
		t.Fatalf("holder %q", got)
	}
	c.Observed("home", "x", 9, t0.Add(-90*time.Minute)) // older than the kept one: ignored
	if got := c.Holder("home", snap, time.Minute, nil); got != "y" {
		t.Fatalf("holder %q", got)
	}
	// a replay that no longer has a claim leaves nothing behind
	c.Begin()
	c.Observed("home", "y", 6, t0.Add(-time.Hour))
	c.Commit()
	if got := c.Claimants("home"); !slices.Equal(got, []string{"y"}) {
		t.Fatalf("claimants %v", got)
	}
}

func TestClaimsNowRunsOnByTheLocalClock(t *testing.T) {
	local := t0
	c := &Claims{Clock: func() time.Time { return local }}
	c.Seed(t0)
	local = t0.Add(5 * time.Minute)
	if got := c.Now(); !got.Equal(t0.Add(5 * time.Minute)) {
		t.Fatalf("now %v", got)
	}
	c.Seed(t0.Add(-time.Hour)) // older: no change
	if got := c.Now(); !got.Equal(t0.Add(5 * time.Minute)) {
		t.Fatalf("now %v", got)
	}
}

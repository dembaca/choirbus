package callout

// #1401 (RT-6.38 step 2, RT-6.35 step 3a): a crown claim the presence consumer pushed to a host's
// dead connection, which the server still counted alive, was gone for good: the consumer was kept
// at the next login. A login whose hello says `lost` now makes the presence consumer anew, paused
// like the channels', so its replay of every presence subject reaches the new connection. A
// scheduled renewal and an older host's login (no `lost`) keep it. The rig is lost_posts_test.go's.

import (
	"testing"
	"time"
)

// A claim published while A is frozen reaches B, whose hello says lost: the presence consumer is
// made anew, paused, and its replay comes only after the pause.
func TestALostLoginRemakesThePresenceConsumerPaused1401(t *testing.T) {
	c := lostLab(t)
	host := newHost()
	d := &freezeDialer{}
	a, err := c.loginVia("alice", host, Hello{Home: "home"}, d)
	if err != nil {
		t.Fatal(err)
	}
	before := c.createdAt(a, "PRESENCE", "_presence")
	d.conn.frozen.Store(true)
	c.publishIn("PRESENCE", "presence.crown.home.agent-other", "r2")
	b, err := c.loginVia("alice", host, Hello{Home: "home", Lost: true}, &freezeDialer{})
	if err != nil {
		t.Fatal(err)
	}
	until, created := c.pausedIn("PRESENCE", b.name+"_presence")
	if !created.After(before) || until.IsZero() {
		t.Fatalf("the presence consumer of a lost login: created %v -> %v, paused until %v", before, created, until)
	}
	bch := c.listen(b, "deliver."+b.name+".presence")
	if early := take(bch, lostPause/2); has(early, "r2") {
		t.Fatal("the replay came within the pause")
	}
	if got := take(bch, lostPause+2*time.Second); count(got, "r2") != 1 {
		t.Fatalf("B did not receive the claim once after the pause: %d messages", len(got))
	}
}

// A scheduled renewal (no lost) keeps the presence consumer, unpaused: only a loss replays it.
func TestARenewalKeepsThePresenceConsumer1401(t *testing.T) {
	c := lostLab(t)
	host := newHost()
	a := c.mustLogin("alice", host, Hello{Home: "home"})
	before := c.createdAt(a, "PRESENCE", "_presence")
	c.mustLogin("alice", host, Hello{Home: "home"})
	until, created := c.pausedIn("PRESENCE", a.name+"_presence")
	if !created.Equal(before) || !until.IsZero() {
		t.Fatalf("a renewal changed the presence consumer: created %v -> %v, paused until %v", before, created, until)
	}
}

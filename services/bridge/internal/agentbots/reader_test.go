package agentbots

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/presence"
)

// RT-6.67 step 1: the person-DM reader's access keeps no bot alive. A reader that
// reads every hour, and a notice it posts, mark nothing the sweep reads: the bot of
// an agent without a presence is still disabled after the keep time, and after that
// the access gives no bot and enables none.
func TestRT667ReaderKeepsNoBotAlive(t *testing.T) {
	f, b, snap, c, id := sweepWorld(t)
	s := &Sweeper{Bots: b, Keep: 24 * time.Hour, Start: t0}
	for h := 1; h <= 24; h++ {
		c.at(time.Duration(h) * time.Hour)
		cl, err := b.Reader(context.Background(), "agent-a")
		if err != nil || cl == nil {
			t.Fatalf("hour %d: no reader: %v", h, err)
		}
	}
	c.at(25 * time.Hour)
	if n := pass(s, snap, c); n != 1 || !f.disabled(id) {
		t.Fatalf("the read bot was not swept: %d, disabled %v", n, f.disabled(id))
	}
	c.add(time.Minute)
	if cl, err := b.Reader(context.Background(), "agent-a"); !errors.Is(err, ErrNotEnabled) || cl != nil {
		t.Fatalf("a swept bot was given to the reader: %v %v", cl, err)
	}
	if !f.disabled(id) || len(f.toggled) != 1 {
		t.Fatalf("the reader enabled the swept bot: disabled %v, toggled %v", f.disabled(id), f.toggled)
	}
}

// RT-6.67 step 1: after a restart the access finds an enabled bot and mints its token
// without setting it up; for an agent with no bot it creates none.
func TestRT667ReaderSetsNoBotUp(t *testing.T) {
	f := newFake(t)
	snap := presence.New()
	snap.Observed("agent-a", "alice~x", "", presence.Online, t0)
	b := newBots(t, f, snap)
	if cl, err := b.Reader(context.Background(), "agent-a"); !errors.Is(err, ErrNotEnabled) || cl != nil {
		t.Fatalf("a reader for an agent without a bot: %v %v", cl, err)
	}
	if f.created != 0 {
		t.Fatalf("the reader created %d bots", f.created)
	}
	if b.Bot(context.Background(), "agent-a", "home") == nil {
		t.Fatal("no bot")
	}
	id := botID(f, "bb-agent-a")
	restarted := newBots(t, f, snap)
	cl, err := restarted.Reader(context.Background(), "agent-a")
	// the posting path's token and the reader's own: neither revokes the other
	if err != nil || cl == nil || f.created != 1 || f.activeTokens(id) != 2 {
		t.Fatalf("after a restart: %v %v, created %d, tokens %d", cl, err, f.created, f.activeTokens(id))
	}
	if n := restarted.entry("agent-a").posted.Load(); n != 0 {
		t.Fatal("the reader marked the agent as posting")
	}
}

// RT-6.67 step 1 (rights): the reader holds a client of its own and never fills the
// posting paths' one. After a restart the reader reaches the bot first; when the
// owner's account is then deactivated, the posting path still refuses the bot
// (its setUp runs, as without the reader). And the two tokens never revoke each
// other: a new posting token leaves the reader's, a new reader token the posting one.
func TestRT667TheReaderHoldsItsOwnClient(t *testing.T) {
	f := newFake(t)
	snap := presence.New()
	snap.Observed("agent-a", "alice~x", "", presence.Online, t0)
	b := newBots(t, f, snap)
	if b.Bot(context.Background(), "agent-a", "home") == nil {
		t.Fatal("no bot")
	}
	id := botID(f, "bb-agent-a")
	restarted := newBots(t, f, snap)
	c := newClock(t0)
	restarted.Now = c.now
	reader, err := restarted.Reader(context.Background(), "agent-a")
	if err != nil || reader == nil {
		t.Fatalf("no reader: %v", err)
	}
	if e := restarted.entry("agent-a"); e.client != nil {
		t.Fatal("the reader filled the posting paths' client")
	}
	f.mu.Lock()
	f.users["alice"]["delete_at"] = float64(1)
	f.mu.Unlock()
	if c, err := restarted.Client(context.Background(), "agent-a", "home"); err == nil || c != nil {
		t.Fatalf("the posting path handed out the bot of a deactivated owner: %v", err)
	}
	f.mu.Lock()
	delete(f.users["alice"], "delete_at")
	f.mu.Unlock()
	c.add(24 * time.Hour) // past the refusal's backoff
	if restarted.Bot(context.Background(), "agent-a", "home") == nil {
		t.Fatal("no posting bot")
	}
	if n := f.activeTokens(id); n != 2 {
		t.Fatalf("a posting mint revoked the reader's token: %d active", n)
	}
	restarted.ForgetReader("agent-a")
	if _, err := restarted.Reader(context.Background(), "agent-a"); err != nil {
		t.Fatal(err)
	}
	if n := f.activeTokens(id); n != 2 {
		t.Fatalf("a reader mint revoked the posting token: %d active", n)
	}
}

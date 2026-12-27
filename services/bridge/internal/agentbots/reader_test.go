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
	restarted.ForgetReader(context.Background(), "agent-a")
	if _, err := restarted.Reader(context.Background(), "agent-a"); err != nil {
		t.Fatal(err)
	}
	if n := f.activeTokens(id); n != 2 {
		t.Fatalf("a reader mint revoked the posting token: %d active", n)
	}
}

// readerTokens counts the bot's active tokens the DM reader minted.
func readerTokens(f *fakeMM, id string) int {
	f.mu.Lock()
	defer f.mu.Unlock()
	n := 0
	for _, t := range f.tokens[id] {
		if t["is_active"] == true && t["description"] == ReaderTokenDescription {
			n++
		}
	}
	return n
}

func deactivate(f *fakeMM, user string, off bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if off {
		f.users[user]["delete_at"] = float64(1)
	} else {
		delete(f.users[user], "delete_at")
	}
}

// RT-6.67 step 1 (rights): an owner who is no active person gets no reader: after
// a restart nothing is minted for the bot.
func TestRT667AnInactiveOwnerGetsNoReader(t *testing.T) {
	f, _, snap, c, id := sweepWorld(t)
	deactivate(f, "alice", true)
	restarted := newBots(t, f, snap)
	restarted.Now = c.now
	if cl, err := restarted.Reader(context.Background(), "agent-a"); !errors.Is(err, ErrNotEnabled) || cl != nil {
		t.Fatalf("a deactivated owner's bot was read: %v %v", cl, err)
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("%d reader tokens minted", n)
	}
}

// RT-6.67 step 1 (rights): a held reader's owner is asked again after
// ReaderRecheck; once the owner is deactivated the client goes and its token is
// revoked.
func TestRT667TheReaderChecksTheOwnerOnUse(t *testing.T) {
	f, b, _, c, id := sweepWorld(t)
	if cl, err := b.Reader(context.Background(), "agent-a"); err != nil || cl == nil {
		t.Fatalf("no reader: %v", err)
	}
	deactivate(f, "alice", true)
	c.add(ReaderRecheck / 2)
	if cl, _ := b.Reader(context.Background(), "agent-a"); cl == nil {
		t.Fatal("asked again within ReaderRecheck")
	}
	c.add(ReaderRecheck)
	if cl, err := b.Reader(context.Background(), "agent-a"); !errors.Is(err, ErrNotEnabled) || cl != nil {
		t.Fatalf("a deactivated owner's reader: %v %v", cl, err)
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("the reader's token stays: %d", n)
	}
}

// RT-6.67 step 1 (rights): a refused token (ForgetReader) and the bridge's end
// (RevokeReaders) revoke the reader's token.
func TestRT667DroppingTheReaderRevokesItsToken(t *testing.T) {
	f, b, _, _, id := sweepWorld(t)
	ctx := context.Background()
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	b.ForgetReader(ctx, "agent-a")
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("after ForgetReader: %d", n)
	}
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	b.RevokeReaders(ctx)
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("after RevokeReaders: %d", n)
	}
}

// RT-6.67 step 1: Enabled lists the bridge's enabled agent bots; a restart without
// any presence gets a listed bot's reader only by the bridge's own last attestation
// record of the agent, whose owner the bot's owner must be.
func TestRT667EnabledListsTheBotsWithoutAPresence(t *testing.T) {
	f, _, _, c, _ := sweepWorld(t)
	restarted := newBots(t, f, presence.New())
	restarted.Now = c.now
	if _, err := restarted.Reader(context.Background(), "agent-a"); err == nil {
		t.Fatal("a reader without a presence or a record")
	}
	att := &presence.Attestations{Now: c.now}
	att.Observed("agent-a", presence.Attestation{Owner: "alice.x", Exp: t0.Add(time.Minute)}, 1)
	restarted.Aliases = att // the bridge's own last record binds the agent to alice
	names, _, err := restarted.Enabled(context.Background())
	if err != nil || len(names) != 1 || names[0] != "agent-a" {
		t.Fatalf("enabled %v %v", names, err)
	}
	if cl, err := restarted.Reader(context.Background(), "agent-a"); err != nil || cl == nil {
		t.Fatalf("no reader for a listed bot: %v", err)
	}
}

// RT-6.67 step 11: only the failed reader is dropped: a client the bridge no
// longer holds drops and revokes nothing, the one it holds is dropped.
func TestRT667OnlyTheFailedReaderIsDropped(t *testing.T) {
	f, b, _, _, id := sweepWorld(t)
	ctx := context.Background()
	old, err := b.Reader(ctx, "agent-a")
	if err != nil {
		t.Fatal(err)
	}
	b.ForgetReader(ctx, "agent-a")
	held, err := b.Reader(ctx, "agent-a")
	if err != nil || held == old {
		t.Fatalf("a new reader: %v", err)
	}
	b.ForgetReaderIf(ctx, "agent-a", old)
	if n := readerTokens(f, id); n != 1 {
		t.Fatalf("an old client's refusal revoked the held token: %d active", n)
	}
	b.ForgetReaderIf(ctx, "agent-a", held)
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("the held reader's refusal: %d active", n)
	}
}

// RT-6.67 step 11: the held reader a reply's refusal drops is revoked as every
// dropped reader is: a revoke that fails stays owed and is tried at the next list.
func TestRT667AFailedReadersRevokeIsOwedUntilItSucceeds(t *testing.T) {
	f, b, _, _, id := sweepWorld(t)
	ctx := context.Background()
	held, err := b.Reader(ctx, "agent-a")
	if err != nil {
		t.Fatal(err)
	}
	f.mu.Lock()
	f.failRevoke = true
	f.mu.Unlock()
	b.ForgetReaderIf(ctx, "agent-a", held)
	if n := readerTokens(f, id); n != 1 {
		t.Fatalf("the failing revoke: %d active", n)
	}
	f.mu.Lock()
	f.failRevoke = false
	f.mu.Unlock()
	if _, _, err := b.Enabled(ctx); err != nil {
		t.Fatal(err)
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("not revoked at the next list: %d", n)
	}
}

// RT-6.67 step 1: a withdrawn binding ends the reader. The agent's presence is
// there but its owner's anchor binds no account any more: the held reader goes and
// its token is revoked, and the owner the list of enabled bots names on the bot
// does not stand in for it.
func TestRT667AWithdrawnBindingEndsTheReader(t *testing.T) {
	f := newFake(t)
	snap := presence.New()
	snap.Observed("agent-a", "alice~x", "", presence.Online, t0)
	o := aliceRecord()
	b := newBotsOf(t, f, snap, o)
	c := newClock(t0)
	b.Now = c.now
	if b.Bot(context.Background(), "agent-a", "home") == nil {
		t.Fatal("no bot")
	}
	id := botID(f, "bb-agent-a")
	ctx := context.Background()
	if _, _, err := b.Enabled(ctx); err != nil {
		t.Fatal(err)
	}
	if cl, err := b.Reader(ctx, "agent-a"); err != nil || cl == nil {
		t.Fatalf("no reader: %v", err)
	}
	delete(o, "alice.x") // the binding withdrawn
	if cl, err := b.Reader(ctx, "agent-a"); err == nil || cl != nil {
		t.Fatalf("a reader after the binding was withdrawn: %v", err)
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("the reader's token stays: %d", n)
	}
}

// RT-6.67 step 1: a reader's token is revoked until the revoke succeeds: a revoke
// that fails is tried again at the next use and at the next list of enabled bots.
func TestRT667AReadersTokenIsRevokedUntilTheRevokeSucceeds(t *testing.T) {
	f, b, _, _, id := sweepWorld(t)
	ctx := context.Background()
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.mu.Lock()
	f.failRevoke = true
	f.mu.Unlock()
	b.ForgetReader(ctx, "agent-a")
	if n := readerTokens(f, id); n != 1 {
		t.Fatalf("the failing revoke: %d active", n)
	}
	f.mu.Lock()
	f.failRevoke = false
	f.mu.Unlock()
	if _, _, err := b.Enabled(ctx); err != nil {
		t.Fatal(err)
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("not revoked at the next list: %d", n)
	}
}

// RT-6.67 step 1: a held reader's owner is asked once a minute per owner, however
// many bots they own.
func TestRT667TheOwnerIsAskedOncePerOwner(t *testing.T) {
	f := newFake(t)
	snap := presence.New()
	names := []string{"agent-a", "agent-b", "agent-c"}
	for _, n := range names {
		snap.Observed(n, "alice~x", "", presence.Online, t0)
	}
	b := newBots(t, f, snap)
	c := newClock(t0)
	b.Now = c.now
	ctx := context.Background()
	for _, n := range names {
		if b.Bot(ctx, n, "home") == nil {
			t.Fatalf("no bot %s", n)
		}
		if _, err := b.Reader(ctx, n); err != nil {
			t.Fatal(err)
		}
	}
	c.add(2 * ReaderRecheck)
	f.mu.Lock()
	before := f.userReads["alice"]
	f.mu.Unlock()
	for _, n := range names {
		if _, err := b.Reader(ctx, n); err != nil {
			t.Fatal(err)
		}
	}
	f.mu.Lock()
	asked := f.userReads["alice"] - before
	f.mu.Unlock()
	if asked != 1 {
		t.Fatalf("the owner asked %d times for 3 bots", asked)
	}
}

// RT-6.67 step 1: without a presence, a bot the bridge's own records do not bind
// gets no reader, whatever Mattermost names as its owner and its mark.
func TestRT667NoRecordNoReader(t *testing.T) {
	f, _, _, c, id := sweepWorld(t)
	restarted := newBots(t, f, presence.New())
	restarted.Now = c.now
	restarted.Aliases = &presence.Attestations{Now: c.now} // no record of agent-a
	if names, _, _ := restarted.Enabled(context.Background()); len(names) != 1 {
		t.Fatalf("listed %v", names)
	}
	if cl, err := restarted.Reader(context.Background(), "agent-a"); err == nil || cl != nil {
		t.Fatal("a reader without the bridge's own record")
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("%d reader tokens minted", n)
	}
}

// RT-6.67 step 1: the bot's owner in Mattermost must be the owner the binding
// names: a bot another account owns gets no reader.
func TestRT667TheBotsOwnerMustBeTheBindingsOwner(t *testing.T) {
	f, b, _, c, id := sweepWorld(t)
	f.mu.Lock()
	f.bots[id]["owner_id"] = "bob"
	f.mu.Unlock()
	c.add(time.Minute)
	if cl, err := b.Reader(context.Background(), "agent-a"); !errors.Is(err, ErrNotEnabled) || cl != nil {
		t.Fatalf("a reader for a bot another account owns: %v %v", cl, err)
	}
}

// RT-6.67 step 1: a reader token from before a restart is revoked once the agent
// gets no reader: the owner no active person, or the binding withdrawn.
func TestRT667AStaleReaderTokenIsRevoked(t *testing.T) {
	for _, tc := range []struct {
		name string
		cut  func(f *fakeMM, o owners)
	}{
		{"owner no active person", func(f *fakeMM, _ owners) { deactivate(f, "alice", true) }},
		{"binding withdrawn", func(_ *fakeMM, o owners) { delete(o, "alice.x") }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := newFake(t)
			snap := presence.New()
			snap.Observed("agent-a", "alice~x", "", presence.Online, t0)
			b := newBots(t, f, snap)
			if b.Bot(context.Background(), "agent-a", "home") == nil {
				t.Fatal("no bot")
			}
			id := botID(f, "bb-agent-a")
			if _, err := b.Reader(context.Background(), "agent-a"); err != nil {
				t.Fatal(err)
			}
			o := aliceRecord()
			restarted := newBotsOf(t, f, snap, o) // the first process died holding it
			tc.cut(f, o)
			if cl, _ := restarted.Reader(context.Background(), "agent-a"); cl != nil {
				t.Fatal("a reader after the cut")
			}
			if n := readerTokens(f, id); n != 0 {
				t.Fatalf("the earlier reader token stays: %d", n)
			}
		})
	}
}

// RT-6.67 step 1: the owner is asked again within a minute, and a check that fails
// for a while keeps the reader.
func TestRT667TheOwnerCheckIsWithinAMinuteAndAFailureKeepsTheReader(t *testing.T) {
	f, b, _, c, _ := sweepWorld(t)
	ctx := context.Background()
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.mu.Lock()
	before := f.userReads["alice"]
	f.mu.Unlock()
	c.add(time.Minute)
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.mu.Lock()
	asked := f.userReads["alice"] - before
	f.users["alice"]["fail"] = true
	f.mu.Unlock()
	if asked != 1 {
		t.Fatalf("asked %d times after a minute", asked)
	}
	c.add(time.Minute)
	if cl, err := b.Reader(ctx, "agent-a"); err != nil || cl == nil {
		t.Fatalf("a failed owner check dropped the reader: %v", err)
	}
}

// RT-6.67 step 1: minting a reader revokes the bot's earlier reader tokens, one
// from before a restart too.
func TestRT667AMintRevokesTheEarlierReaderTokens(t *testing.T) {
	f, b, snap, c, id := sweepWorld(t)
	if _, err := b.Reader(context.Background(), "agent-a"); err != nil {
		t.Fatal(err)
	}
	restarted := newBots(t, f, snap)
	restarted.Now = c.now
	if _, err := restarted.Reader(context.Background(), "agent-a"); err != nil {
		t.Fatal(err)
	}
	if n := readerTokens(f, id); n != 1 {
		t.Fatalf("%d reader tokens after a restart's mint", n)
	}
}

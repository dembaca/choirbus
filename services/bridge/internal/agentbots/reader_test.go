package agentbots

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/registrar/core"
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
	// while it is owed the access mints none, and its refusal is no "not enabled":
	// a reply asks again (`retry`), never `no_bot`
	if cl, err := b.Reader(ctx, "agent-a"); err == nil || cl != nil || errors.Is(err, ErrNotEnabled) {
		t.Fatalf("a reader while a revoke is owed: %v %v", cl, err)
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
	if cl, err := b.Reader(ctx, "agent-a"); err != nil || cl == nil || cl == held {
		t.Fatalf("no new reader once the revoke went through: %v", err)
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
	att := &presence.Attestations{Now: c.now}
	att.Observed("agent-a", presence.Attestation{Owner: "alice.x", Exp: t0.Add(time.Hour)}, 1)
	b.Aliases = att      // the record would bind it: a presence without a binding must not fall back to it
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

func (f *fakeMM) served() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.calls
}

func (f *fakeMM) locked(fn func()) {
	f.mu.Lock()
	defer f.mu.Unlock()
	fn()
}

// RT-6.67 step 1: each request of the reader's access is charged before it goes.
func TestRT667EachRequestIsChargedBeforeItGoes(t *testing.T) {
	f, b, _, _, _ := sweepWorld(t)
	var charged atomic.Int64
	var at []int64 // the charges made when each request arrived
	f.locked(func() { f.onCall = func() { at = append(at, charged.Load()) } })
	ctx := mm.WithThrottle(context.Background(), func(context.Context) { charged.Add(1) })
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.locked(func() { f.onCall = nil })
	if len(at) == 0 {
		t.Fatal("no request")
	}
	for i, c := range at {
		if c < int64(i+1) {
			t.Fatalf("request %d went with %d charges: charged late (%v)", i+1, c, at)
		}
	}
}

// RT-6.67 step 1: an owed revoke never touches a token issued after it: no mint
// while a revoke is owed, and the token minted after it went is kept by the next
// list.
func TestRT667AnOwedRevokeNeverTouchesANewerToken(t *testing.T) {
	f, b, _, _, id := sweepWorld(t)
	ctx := context.Background()
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.locked(func() { f.failRevokes = 2 }) // the revoke at the drop and the one after it
	b.ForgetReader(ctx, "agent-a")
	if cl, err := b.Reader(ctx, "agent-a"); err == nil || cl != nil {
		t.Fatal("a mint while a revoke is owed")
	}
	cl, err := b.Reader(ctx, "agent-a")
	if err != nil || cl == nil {
		t.Fatalf("no reader once the revoke went: %v", err)
	}
	if _, _, err := b.Enabled(ctx); err != nil {
		t.Fatal(err)
	}
	if n := readerTokens(f, id); n != 1 {
		t.Fatalf("the newer token was touched: %d active", n)
	}
}

// RT-6.67 step 1: a token whose issue may have happened is revoked: a mint whose
// answer is lost leaves a token, revoked once the agent gets no reader.
func TestRT667ATokenWhoseIssueMayHaveHappenedIsRevoked(t *testing.T) {
	f, b, _, c, id := sweepWorld(t)
	ctx := context.Background()
	deactivate(f, "alice", true)
	if cl, _ := b.Reader(ctx, "agent-a"); cl != nil {
		t.Fatal("a reader for an inactive owner")
	}
	deactivate(f, "alice", false)
	c.add(time.Minute)
	f.locked(func() { f.loseIssue = true })
	if cl, _ := b.Reader(ctx, "agent-a"); cl != nil {
		t.Fatal("a reader from a lost answer")
	}
	f.locked(func() { f.loseIssue = false })
	if n := readerTokens(f, id); n != 1 {
		t.Fatalf("the lost mint left %d tokens", n)
	}
	deactivate(f, "alice", true)
	c.add(time.Minute)
	if cl, _ := b.Reader(ctx, "agent-a"); cl != nil {
		t.Fatal("a reader for an inactive owner")
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("the token of the lost answer stays: %d", n)
	}
}

// RT-6.67 step 1: once its stale tokens are revoked, an agent without a reader
// costs no further revoke.
func TestRT667StaleTokensAreRevokedOnce(t *testing.T) {
	f, b, _, _, _ := sweepWorld(t)
	ctx := context.Background()
	deactivate(f, "alice", true)
	if cl, _ := b.Reader(ctx, "agent-a"); cl != nil {
		t.Fatal("a reader for an inactive owner")
	}
	f.mu.Lock()
	base := f.tokenCalls
	f.mu.Unlock()
	if cl, _ := b.Reader(ctx, "agent-a"); cl != nil {
		t.Fatal("a reader for an inactive owner")
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	if n := f.tokenCalls - base; n != 0 {
		t.Fatalf("the second refusal made %d token requests", n)
	}
}

// RT-6.67 step 1: the sweep takes the reader's lock before it revokes; a reader at
// work leaves the bot, its tokens untouched, to the next pass.
func TestRT667TheSweepWaitsForTheReader(t *testing.T) {
	f, b, snap, c, id := sweepWorld(t)
	if _, err := b.Reader(context.Background(), "agent-a"); err != nil {
		t.Fatal(err)
	}
	s := &Sweeper{Bots: b, Keep: 24 * time.Hour, Start: t0}
	c.at(25 * time.Hour)
	e := b.entry("agent-a")
	e.rmu.Lock()
	done := make(chan int, 1)
	go func() { done <- pass(s, snap, c) }()
	select {
	case n := <-done:
		e.rmu.Unlock()
		if n != 0 || f.disabled(id) || readerTokens(f, id) != 1 {
			t.Fatalf("swept while the reader was at work: %d, reader tokens %d", n, readerTokens(f, id))
		}
	case <-time.After(5 * time.Second):
		touched := readerTokens(f, id) != 1
		e.rmu.Unlock()
		<-done
		t.Fatalf("the sweep waits on the reader's lock (tokens revoked first: %v)", touched)
	}
	if n := pass(s, snap, c); n != 1 || !f.disabled(id) {
		t.Fatalf("not swept at the next pass: %d", n)
	}
}

// RT-6.67 step 1: a sweep that revoked every token leaves no revoke owed and the
// agent cleaned: the next refusal costs no request.
func TestRT667TheSweepSettlesTheReadersRevokes(t *testing.T) {
	f, b, snap, c, _ := sweepWorld(t)
	ctx := context.Background()
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.locked(func() { f.failRevoke = true })
	b.ForgetReader(ctx, "agent-a")
	f.locked(func() { f.failRevoke = false })
	e := b.entry("agent-a")
	e.rmu.Lock()
	e.cleaned = false
	e.rmu.Unlock()
	s := &Sweeper{Bots: b, Keep: 24 * time.Hour, Start: t0}
	c.at(25 * time.Hour)
	if n := pass(s, snap, c); n != 1 {
		t.Fatalf("swept %d", n)
	}
	e.rmu.Lock()
	defer e.rmu.Unlock()
	if len(e.owed) != 0 || !e.cleaned {
		t.Fatalf("after the sweep: owed %v, cleaned %v", e.owed, e.cleaned)
	}
}

// RT-6.67 step 1: the reader holds its own lock, never the posting paths' one: a
// post at work does not hold it up.
func TestRT667TheReaderTakesNotThePostingLock(t *testing.T) {
	_, b, _, _, _ := sweepWorld(t)
	e := b.entry("agent-a")
	e.mu.Lock()
	defer e.mu.Unlock()
	done := make(chan error, 1)
	go func() { _, err := b.Reader(context.Background(), "agent-a"); done <- err }()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the reader waits on the posting lock")
	}
}

// RT-6.67 step 1: a reader whose owner cannot be confirmed for 10 min ends, and a
// failing check is not asked again at every use.
func TestRT667AReaderWhoseOwnerCannotBeConfirmedEnds(t *testing.T) {
	f, b, _, c, id := sweepWorld(t)
	ctx := context.Background()
	if cl, err := b.Reader(ctx, "agent-a"); err != nil || cl == nil {
		t.Fatalf("no reader: %v", err)
	}
	f.locked(func() { f.users["alice"]["fail"] = true })
	f.locked(func() { f.userReads = map[string]int{} })
	for i := 0; i < 9*60; i++ { // a use a second for 9 minutes
		c.add(time.Second)
		if cl, _ := b.Reader(ctx, "agent-a"); cl == nil {
			t.Fatalf("the reader ended after %d s", i+1)
		}
	}
	f.mu.Lock()
	asked := f.userReads["alice"]
	f.mu.Unlock()
	if asked > 9*60/int(ReaderRecheck/time.Second)+2 {
		t.Fatalf("the failing check was asked %d times", asked)
	}
	c.add(2 * time.Minute)
	if cl, _ := b.Reader(ctx, "agent-a"); cl != nil {
		t.Fatal("a reader whose owner was not confirmed for 11 minutes")
	}
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("its token stays: %d", n)
	}
}

// RT-6.67 step 1: a revoke Mattermost answers 404 (the token or the bot is gone)
// is done: nothing is owed, the mint goes.
func TestRT667ARevokeOfATokenGoneIsDone(t *testing.T) {
	f, b, _, _, _ := sweepWorld(t)
	ctx := context.Background()
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.locked(func() { f.revokeCode = http.StatusNotFound })
	b.ForgetReader(ctx, "agent-a")
	if cl, err := b.Reader(ctx, "agent-a"); err != nil || cl == nil {
		t.Fatalf("no mint after a 404: %v", err)
	}
	e := b.entry("agent-a")
	e.rmu.Lock()
	defer e.rmu.Unlock()
	if len(e.owed) != 0 {
		t.Fatalf("owed %v", e.owed)
	}
}

// RT-6.67 step 1: an owed revoke blocks the mint for its own bot id only: a bot
// made anew under the name gets its reader.
func TestRT667AnOwedRevokeBlocksOnlyItsOwnBot(t *testing.T) {
	f, b, _, _, _ := sweepWorld(t)
	ctx := context.Background()
	f.locked(func() { f.failTokens = map[string]bool{"old-bot": true} })
	e := b.entry("agent-a")
	e.rmu.Lock()
	e.owed = []core.Agent{{ID: "old-bot", Username: "bb-agent-a"}} // the bot deleted since
	e.rmu.Unlock()
	if cl, err := b.Reader(ctx, "agent-a"); err != nil || cl == nil {
		t.Fatalf("the new bot is blocked by the old one's revoke: %v", err)
	}
}

// RT-6.67 step 1: a revoke refused for good (403) keeps blocking the mint and is
// logged once, not at every try.
func TestRT667ARefusedRevokeBlocksAndIsLoggedOnce(t *testing.T) {
	f, b, _, c, _ := sweepWorld(t)
	var buf bytes.Buffer
	b.Log = slog.New(slog.NewTextHandler(&buf, nil))
	ctx := context.Background()
	if _, err := b.Reader(ctx, "agent-a"); err != nil {
		t.Fatal(err)
	}
	f.locked(func() { f.revokeCode = http.StatusForbidden })
	b.ForgetReader(ctx, "agent-a")
	for range 5 {
		c.add(time.Minute)
		if cl, _ := b.Reader(ctx, "agent-a"); cl != nil {
			t.Fatal("a mint while the revoke is refused")
		}
	}
	if n := strings.Count(buf.String(), "was not revoked"); n != 1 {
		t.Fatalf("logged %d times", n)
	}
}

// RT-6.67 step 1: the sweep holds the reader's lock until the bot is disabled: no
// reader token is issued between the revoke and the disable.
func TestRT667TheSweepHoldsTheReadersLockToTheDisable(t *testing.T) {
	f, b, snap, c, _ := sweepWorld(t)
	e := b.entry("agent-a")
	free, seen := false, false
	f.locked(func() {
		f.onKey = func(k string) {
			if strings.HasSuffix(k, "/disable") {
				seen = true
				if e.rmu.TryLock() {
					free = true
					e.rmu.Unlock()
				}
			}
		}
	})
	s := &Sweeper{Bots: b, Keep: 24 * time.Hour, Start: t0}
	c.at(25 * time.Hour)
	if n := pass(s, snap, c); n != 1 {
		t.Fatalf("swept %d", n)
	}
	if !seen || free {
		t.Fatalf("disable seen %v, the reader's lock free at it %v", seen, free)
	}
}

// RT-6.67 step 1: a presence whose owner has no binding gets no reader, also
// when the attestation record names a bound owner: no fallback to the record.
func TestRT667APresenceWithoutABindingNeverFallsBackToTheRecord(t *testing.T) {
	_, b, snap, c, _ := sweepWorld(t)
	snap.Observed("agent-a", "bob~y", "", presence.Online, c.now()) // bob.y is bound to nobody
	att := &presence.Attestations{Now: c.now}
	att.Observed("agent-a", presence.Attestation{Owner: "alice.x", Exp: c.now().Add(time.Hour)}, 1)
	b.Aliases = att
	if cl, err := b.Reader(context.Background(), "agent-a"); err == nil || cl != nil {
		t.Fatalf("a reader by the record: %v", err)
	}
}

// RT-6.67 step 1: a 404 on the token list counts as revoked only once the account
// itself answers 404: an id that is wrong keeps the revoke owed.
func TestRT667AListsNotFoundIsDoneOnlyForAnAccountGone(t *testing.T) {
	for _, gone := range []bool{false, true} {
		f, b, _, _, id := sweepWorld(t)
		ctx := context.Background()
		if _, err := b.Reader(ctx, "agent-a"); err != nil {
			t.Fatal(err)
		}
		f.locked(func() {
			f.noTokens = map[string]bool{id: true}
			if gone {
				delete(f.users, id)
			}
		})
		b.ForgetReader(ctx, "agent-a")
		e := b.entry("agent-a")
		e.rmu.Lock()
		owed := len(e.owed)
		e.rmu.Unlock()
		if gone && owed != 0 || !gone && owed != 1 {
			t.Fatalf("account gone %v: owed %d", gone, owed)
		}
	}
}

// RT-6.67 step 1: a failing owner check, asked again within ReaderRecheck, keeps
// its cause: the error is still Mattermost's status.
func TestRT667AFailedOwnerCheckKeepsItsCause(t *testing.T) {
	f, b, _, _, _ := sweepWorld(t)
	f.locked(func() { f.users["alice"]["fail"] = true })
	ctx := context.Background()
	n := 0
	_, first := b.ownerActive(ctx, "alice", &n)
	_, again := b.ownerActive(ctx, "alice", &n)
	if first == nil || !errors.Is(again, first) || !errors.Is(again, errUnchecked) {
		t.Fatalf("first %v, again %v", first, again)
	}
}

// RT-6.67 step 1: a 404 counts as revoked or gone only with Mattermost's own error
// id in its body; any other 404 (a proxy's) keeps the revoke owed.
func TestRT667A404WithoutMattermostsIDKeepsTheRevokeOwed(t *testing.T) {
	for _, tc := range []struct {
		name string
		set  func(f *fakeMM, id string)
	}{
		{"revoke", func(f *fakeMM, _ string) { f.revokeCode = http.StatusNotFound }},
		{"token list", func(f *fakeMM, id string) { f.noTokens = map[string]bool{id: true}; delete(f.users, id) }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f, b, _, _, id := sweepWorld(t)
			ctx := context.Background()
			if _, err := b.Reader(ctx, "agent-a"); err != nil {
				t.Fatal(err)
			}
			f.locked(func() { f.bare404 = true; tc.set(f, id) })
			b.ForgetReader(ctx, "agent-a")
			e := b.entry("agent-a")
			e.rmu.Lock()
			defer e.rmu.Unlock()
			if len(e.owed) != 1 {
				t.Fatalf("owed %v after a bare 404", e.owed)
			}
		})
	}
}

// RT-6.67 step 1: when the bot cannot be looked up, the earlier reader tokens'
// revoke is logged as owed and done at a later call.
func TestRT667AnUnfoundReadersRevokeIsLoggedAndOwed(t *testing.T) {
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
	restarted := newBotsOf(t, f, snap, o)
	var mu sync.Mutex
	var buf strings.Builder
	restarted.Log = slog.New(slog.NewTextHandler(writerFunc(func(p []byte) (int, error) {
		mu.Lock()
		defer mu.Unlock()
		return buf.Write(p)
	}), nil))
	delete(o, "alice.x")
	f.locked(func() { f.bareNames = map[string]bool{"bb-agent-a": true} })
	if cl, _ := restarted.Reader(context.Background(), "agent-a"); cl != nil {
		t.Fatal("a reader after the cut")
	}
	mu.Lock()
	logged := strings.Contains(buf.String(), "the DM reader's bot was not found")
	mu.Unlock()
	if !logged || readerTokens(f, id) == 0 {
		t.Fatalf("logged %v, tokens %d", logged, readerTokens(f, id))
	}
	f.locked(func() { f.bareNames = nil })
	_, _ = restarted.Reader(context.Background(), "agent-a")
	if n := readerTokens(f, id); n != 0 {
		t.Fatalf("the owed revoke was not done: %d", n)
	}
}

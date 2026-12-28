package agentbots

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/registrar/core"
)

// ErrNotEnabled says the agent has no enabled bot of the bridge's: none was
// made, the sweep or an admin disabled it, or another account owns it. The
// person-DM reader then reads nothing for the agent (RT-6.67 step 1).
var ErrNotEnabled = errors.New("agentbots: the agent has no enabled bot")

// Reader returns name's own bot for reading its DMs (RT-6.67 step 1): only a
// bot already enabled, owned by the account the binding names, which is an active
// person, with no setUp (nothing is created, enabled again or renamed) and without
// marking the agent as posting, so neither the reader nor a notice to a person
// keeps a bot alive for the sweep (RT-6.44 step 8). Its client is its own, with a
// token of its own (ReaderTokenDescription): it never fills the posting paths'
// client, whose setUp and checks stay theirs, and the two tokens never revoke each
// other.
func (b *Bots) Reader(ctx context.Context, name string) (*mm.Client, error) {
	c, _, err := b.ReaderCounted(ctx, name)
	return c, err
}

// ReaderCounted is Reader with the number of Mattermost requests it made (0 for a
// client held, or a refusal from the bridge's own records). Each request is
// charged before it goes, to the throttle the context carries (mm.WithThrottle).
// It holds the entry's reader lock, never the posting paths' one, across its
// requests.
func (b *Bots) ReaderCounted(ctx context.Context, name string) (*mm.Client, int, error) {
	if !b.CanHave(name) {
		return nil, 0, fmt.Errorf("%q is no Mattermost username: no bot of its own", b.Prefix+name)
	}
	e := b.entry(name)
	if err := e.rmu.LockCtx(ctx); err != nil {
		return nil, 0, fmt.Errorf("agentbots: the reader's lock: %w", err) // a request's wait ends with it
	}
	defer e.rmu.Unlock()
	n := 0
	b.settleRevokes(ctx, e, &n)
	owner := b.readerOwnerOf(name)
	if owner == "" {
		b.dropReader(ctx, e, &n)
		b.revokeStale(ctx, e, name, core.Agent{}, &n) // a token from before a restart
		return nil, n, b.noOwner(name)
	}
	if e.reader != nil && e.readerOwner == owner {
		return b.heldReader(ctx, e, &n)
	}
	b.dropReader(ctx, e, &n)
	a, err := b.enabledBot(ctx, name, owner, &n)
	if errors.Is(err, ErrNotEnabled) {
		b.revokeStale(ctx, e, name, a, &n)
	}
	if err != nil {
		return nil, n, err
	}
	if owes(e, a.ID) {
		// an owed revoke never touches a token issued after it: no mint for that
		// bot until it went
		return nil, n, errors.New("agentbots: a revoke of the DM reader's token is still owed")
	}
	b.tick(ctx, &n, 2) // the token list and, mostly, one revocation
	if err := b.Admin.RevokeIssuedAs(ctx, a, ReaderTokenDescription); err != nil {
		return nil, n, fmt.Errorf("revoke the reader's earlier tokens: %w", err)
	}
	// a token whose issue may have happened is revoked: from here a lost answer
	// leaves the agent uncleaned, so its next "no reader" revokes the token
	e.cleaned = false
	b.tick(ctx, &n, 1)
	tok, err := b.Admin.IssueCredentialAs(ctx, a, ReaderTokenDescription)
	if err != nil {
		return nil, n, fmt.Errorf("mint the reader's token: %w", err)
	}
	e.reader, e.readerOwner, e.readerAgent, e.readerChecked = mm.New(b.URL, tok).As(a.ID), owner, a, b.now()
	e.cleaned = false
	return e.reader, n, nil
}

// tick counts k Mattermost requests and charges each, before it goes, to the
// throttle the context carries.
func (b *Bots) tick(ctx context.Context, n *int, k int) {
	*n += k
	for range k {
		mm.Throttle(ctx)
	}
}

// ReaderRecheck is how long a held reader's owner counts as an active person
// before Mattermost is asked again (RT-6.67 step 1): below the person-DM reader's
// minute between lists, so each list asks again.
const ReaderRecheck = 50 * time.Second

// heldReader is the reader's held client while its owner is still an active
// person, asked again after ReaderRecheck; a deactivated owner drops the client
// and revokes its token. A read that fails (a 5xx, the admin token refused) keeps
// the client, logged once, and the next call asks again.
func (b *Bots) heldReader(ctx context.Context, e *entry, n *int) (*mm.Client, int, error) {
	active, err := b.ownerActive(ctx, e.readerOwner, n)
	if err != nil {
		if b.now().Sub(b.confirmedAt(e.readerOwner)) > OwnerUnconfirmed {
			// a reader whose owner cannot be confirmed for 10 min ends
			b.Log.Warn("agentbots: the DM reader's owner was not confirmed for too long; the reader ends", "error", err)
			b.dropReader(ctx, e, n)
			return nil, *n, ErrNotEnabled
		}
		if !e.checkFailed {
			e.checkFailed = true
			b.Log.Warn("agentbots: the DM reader's owner could not be checked; the reader is kept", "error", err)
		}
		return e.reader, *n, nil
	}
	e.checkFailed = false
	if !active {
		b.dropReader(ctx, e, n)
		return nil, *n, ErrNotEnabled
	}
	return e.reader, *n, nil
}

// OwnerUnconfirmed is how long a held reader lives on while its owner's check
// fails: then it ends.
const OwnerUnconfirmed = 10 * time.Minute

// errUnchecked is a failed owner check not asked again yet.
var errUnchecked = errors.New("agentbots: the owner's check failed lately")

type ownerCheck struct {
	at     time.Time // the last check that answered
	active bool
	failed time.Time // the last check that failed, if after at
	err    error     // its error
}

// confirmedAt is when owner was last found an active person (zero: never).
func (b *Bots) confirmedAt(owner string) time.Time {
	b.mu.Lock()
	defer b.mu.Unlock()
	if c, ok := b.ownerChecks[owner]; ok && c.active {
		return c.at
	}
	return time.Time{}
}

// ownerActive says whether owner is an active person, asked of Mattermost at most
// once per ReaderRecheck for each owner, whatever number of bots they own; the
// check is stamped before the request.
func (b *Bots) ownerActive(ctx context.Context, owner string, n *int) (bool, error) {
	now := b.now()
	b.mu.Lock()
	c, ok := b.ownerChecks[owner]
	b.mu.Unlock()
	if ok && now.Sub(c.at) < ReaderRecheck {
		return c.active, nil
	}
	if ok && c.failed.After(c.at) && now.Sub(c.failed) < ReaderRecheck {
		return false, fmt.Errorf("%w: %w", errUnchecked, c.err) // a failing check is not asked again at once
	}
	b.tick(ctx, n, 1)
	human, err := b.Admin.HumanByID(ctx, owner)
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.ownerChecks == nil {
		b.ownerChecks = map[string]ownerCheck{}
	}
	if len(b.ownerChecks) > 4096 {
		// past 4,096 owners only the checks older than OwnerUnconfirmed go: none
		// of them can keep a reader any more
		for o, oc := range b.ownerChecks {
			if now.Sub(oc.at) > OwnerUnconfirmed && now.Sub(oc.failed) > OwnerUnconfirmed {
				delete(b.ownerChecks, o)
			}
		}
	}
	if err != nil {
		if ctx.Err() != nil {
			return false, err // the caller's own end (a reply's bound): no failed check
		}
		c.failed, c.err = now, err
		b.ownerChecks[owner] = c
		return false, err
	}
	b.ownerChecks[owner] = ownerCheck{at: now, active: human != nil}
	return human != nil, nil
}

// dropReader drops the reader's client and revokes its token, on every path that
// ends a reader: an owner gone or changed, a bot no longer enabled, a refused
// token, the bridge's end. A reader's token is revoked until the revoke succeeds
// (settleRevokes). Under e.rmu.
func (b *Bots) dropReader(ctx context.Context, e *entry, n *int) {
	if e.reader == nil {
		return
	}
	e.owed = append(e.owed, e.readerAgent)
	e.reader, e.readerOwner, e.readerAgent, e.readerChecked = nil, "", core.Agent{}, time.Time{}
	b.settleRevokes(ctx, e, n)
	e.cleaned = len(e.owed) == 0
}

// revokeStale revokes the bot's reader tokens once when the agent gets no reader
// and this process holds none: a token minted before a restart goes too. a is the
// bot when known, else it is looked up under both names. Done once per such
// change (cleaned), again after the next mint. Under e.rmu.
func (b *Bots) revokeStale(ctx context.Context, e *entry, name string, a core.Agent, n *int) {
	if e.cleaned {
		return
	}
	bots := []core.Agent{a}
	if a.ID == "" {
		bots = nil
		for _, user := range b.bothBotNames(name) {
			b.tick(ctx, n, 1)
			found, err := b.Admin.FindAgent(ctx, user)
			if err != nil {
				b.Log.Warn("agentbots: the DM reader's bot was not found; its earlier tokens are revoked at the next call",
					"bot", user, "error", err)
				return // the cleanup stays owed
			}
			if found != nil {
				bots = append(bots, *found)
			}
		}
	}
	for _, bot := range bots {
		b.tick(ctx, n, 2)
		if err := b.Admin.RevokeIssuedAs(ctx, bot, ReaderTokenDescription); err != nil {
			return
		}
	}
	e.cleaned = true
}

// settleRevokes revokes the reader tokens still owed: tried at every use of the
// entry, every list of the enabled bots and the bridge's end, a failure kept for
// the next. Under e.rmu.
func (b *Bots) settleRevokes(ctx context.Context, e *entry, n *int) {
	var left []core.Agent
	for _, a := range e.owed {
		b.tick(ctx, n, 2)
		if err := b.Admin.RevokeIssuedAs(ctx, a, ReaderTokenDescription); err != nil {
			if !e.revokeWarned {
				e.revokeWarned = true // once, not at every try
				b.Log.Warn("agentbots: the DM reader's token was not revoked; tried again", "bot", a.Username, "error", err)
			}
			left = append(left, a)
		}
	}
	e.owed = left
	if len(left) == 0 {
		e.revokeWarned = false
	}
}

// owes says whether a revoke of a reader token of the bot id is still owed.
func owes(e *entry, id string) bool {
	for _, a := range e.owed {
		if a.ID == id {
			return true
		}
	}
	return false
}

// ForgetReader drops the reader's client after Mattermost refused its token, and
// revokes it.
func (b *Bots) ForgetReader(ctx context.Context, name string) {
	e := b.entry(name)
	e.rmu.Lock()
	defer e.rmu.Unlock()
	n := 0
	b.dropReader(ctx, e, &n)
}

// ForgetReaderIf is ForgetReader only while c is the reader held: a refusal that
// an older client got drops and revokes nothing (RT-6.67 step 11). The held one's
// token is revoked as dropReader does, owed until the revoke succeeds.
func (b *Bots) ForgetReaderIf(ctx context.Context, name string, c *mm.Client) {
	e := b.entry(name)
	e.rmu.Lock()
	defer e.rmu.Unlock()
	if c == nil || e.reader != c {
		return
	}
	n := 0
	b.dropReader(ctx, e, &n)
}

// RevokeReaders revokes every reader token this process holds or still owes, at
// the bridge's end (best effort).
func (b *Bots) RevokeReaders(ctx context.Context) {
	for _, e := range b.entries() {
		e.rmu.Lock()
		n := 0
		b.dropReader(ctx, e, &n)
		b.settleRevokes(ctx, e, &n)
		e.rmu.Unlock()
	}
}

func (b *Bots) entries() []*entry {
	b.mu.Lock()
	defer b.mu.Unlock()
	out := make([]*entry, 0, len(b.by))
	for _, e := range b.by {
		out = append(out, e)
	}
	return out
}

// settleAll tries every owed revoke; it answers the requests it made.
func (b *Bots) settleAll(ctx context.Context) int {
	n := 0
	for _, e := range b.entries() {
		e.rmu.Lock()
		b.settleRevokes(ctx, e, &n)
		e.rmu.Unlock()
	}
	return n
}

// lastOwner is what the bridge's own last attestation record of the agent binds
// it to, its expiry aside (presence.Attestations.Last): the anchor of its owner.
type lastOwner interface {
	Last(agent string) (presence.Attestation, bool)
}

// readerOwnerOf is the owner a reader checks name's bot against: the account the
// binding ties to the agent's presence owner; with no presence since the start (a
// gone agent's bot still enabled), the account the binding ties to the owner of
// the bridge's own last attestation record of the agent. A presence whose owner
// binds no account gives none: a withdrawn binding ends the reader. Never the
// owner Mattermost names on a bot.
func (b *Bots) readerOwnerOf(name string) string {
	if _, ok := b.Presence.Get(name); ok {
		return b.owner(name)
	}
	last, ok := b.Aliases.(lastOwner)
	if !ok || b.Owners == nil {
		return ""
	}
	att, ok := last.Last(name)
	if !ok || att.Owner == "" {
		return ""
	}
	return b.Owners.Owner(att.Owner)
}

// Enabled names the agents whose bot the bridge made and Mattermost holds
// enabled (its mark, the agent's own username), with the requests it made
// (RT-6.67 step 1). Whether one gets a reader is Reader's to decide.
func (b *Bots) Enabled(ctx context.Context) ([]string, int, error) {
	n := b.settleAll(ctx)
	b.tick(ctx, &n, 1)
	bots, err := b.Admin.ListBots(ctx)
	if err != nil {
		return nil, n, err
	}
	var names []string
	for _, bot := range bots {
		name, ok := b.markedAgent(ctx, bot)
		if !ok || bot.DeleteAt != 0 {
			continue
		}
		names = append(names, name)
	}
	return names, n, nil
}

// enabledBot finds name's bot under either of its usernames (#413): enabled,
// with the bridge's plain mark for name and owned by owner, an active person;
// ErrNotEnabled otherwise, with the bot found when there is one (its reader
// tokens are revoked then). It changes nothing in Mattermost.
func (b *Bots) enabledBot(ctx context.Context, name, owner string, n *int) (core.Agent, error) {
	active, err := b.ownerActive(ctx, owner, n)
	if err != nil {
		return core.Agent{}, err
	}
	var seen core.Agent
	for _, user := range b.bothBotNames(name) {
		b.tick(ctx, n, 1)
		found, err := b.Admin.FindAgent(ctx, user)
		if err != nil {
			return core.Agent{}, err
		}
		if found == nil {
			continue
		}
		seen = *found
		if !active {
			continue // the owner's account is no active person
		}
		b.tick(ctx, n, 1)
		bot, err := b.Admin.BotOf(ctx, found.ID) // nil for a disabled bot
		if err != nil {
			return core.Agent{}, err
		}
		if bot != nil && bot.DeleteAt == 0 && bot.Description == Marker+name && bot.OwnerID == owner {
			return *found, nil
		}
	}
	return seen, ErrNotEnabled
}

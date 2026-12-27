package agentbots

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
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
// client held, or a refusal from the bridge's own records), so the person-DM
// reader charges its request bound only for real requests.
func (b *Bots) ReaderCounted(ctx context.Context, name string) (*mm.Client, int, error) {
	if !b.CanHave(name) {
		return nil, 0, fmt.Errorf("%q is no Mattermost username: no bot of its own", b.Prefix+name)
	}
	e := b.entry(name)
	e.mu.Lock()
	defer e.mu.Unlock()
	owner := b.readerOwnerOf(name)
	n := 0
	if owner == "" {
		b.dropReader(ctx, e, &n)
		return nil, n, b.noOwner(name)
	}
	if e.reader != nil && e.readerOwner == owner {
		return b.heldReader(ctx, e, &n)
	}
	b.dropReader(ctx, e, &n)
	a, err := b.enabledBot(ctx, name, owner, &n)
	if err != nil {
		return nil, n, err
	}
	n += 2 // the token list and, mostly, one revocation
	if err := b.Admin.RevokeIssuedAs(ctx, a, ReaderTokenDescription); err != nil {
		return nil, n, fmt.Errorf("revoke the reader's earlier tokens: %w", err)
	}
	n++
	tok, err := b.Admin.IssueCredentialAs(ctx, a, ReaderTokenDescription)
	if err != nil {
		return nil, n, fmt.Errorf("mint the reader's token: %w", err)
	}
	e.reader, e.readerOwner, e.readerAgent, e.readerChecked = mm.New(b.URL, tok).As(a.ID), owner, a, b.now()
	return e.reader, n, nil
}

// ReaderRecheck is how long a held reader's owner counts as an active person
// before Mattermost is asked again (RT-6.67 step 1).
const ReaderRecheck = time.Minute

// heldReader is the reader's held client while its owner is still an active
// person, asked again after ReaderRecheck; a deactivated owner drops the client
// and revokes its token. A failed read keeps it, the next call asks again.
func (b *Bots) heldReader(ctx context.Context, e *entry, n *int) (*mm.Client, int, error) {
	if b.now().Sub(e.readerChecked) < ReaderRecheck {
		return e.reader, *n, nil
	}
	*n++
	human, err := b.Admin.HumanByID(ctx, e.readerOwner)
	if err != nil {
		return nil, *n, err
	}
	if human == nil {
		b.dropReader(ctx, e, n)
		return nil, *n, ErrNotEnabled
	}
	e.readerChecked = b.now()
	return e.reader, *n, nil
}

// dropReader drops the reader's client and revokes its token (best effort,
// logged), on every path that ends a reader: an owner gone or changed, a bot no
// longer enabled, a refused token, the bridge's end. Under e.mu.
func (b *Bots) dropReader(ctx context.Context, e *entry, n *int) {
	if e.reader == nil {
		return
	}
	*n += 2
	if err := b.Admin.RevokeIssuedAs(ctx, e.readerAgent, ReaderTokenDescription); err != nil {
		b.Log.Warn("agentbots: the DM reader's token was not revoked", "bot", e.readerAgent.Username, "error", err)
	}
	e.reader, e.readerOwner, e.readerAgent, e.readerChecked = nil, "", core.Agent{}, time.Time{}
}

// ForgetReader drops the reader's client after Mattermost refused its token, and
// revokes it.
func (b *Bots) ForgetReader(ctx context.Context, name string) {
	e := b.entry(name)
	e.mu.Lock()
	defer e.mu.Unlock()
	n := 0
	b.dropReader(ctx, e, &n)
}

// ForgetReaderIf is ForgetReader only while c is the reader held: a refusal that
// an older client got drops and revokes nothing (RT-6.67 step 11).
func (b *Bots) ForgetReaderIf(ctx context.Context, name string, c *mm.Client) {
	e := b.entry(name)
	e.mu.Lock()
	defer e.mu.Unlock()
	if c == nil || e.reader != c {
		return
	}
	n := 0
	b.dropReader(ctx, e, &n)
}

// RevokeReaders revokes every reader token this process holds, at the bridge's
// end (best effort).
func (b *Bots) RevokeReaders(ctx context.Context) {
	b.mu.Lock()
	entries := make([]*entry, 0, len(b.by))
	for _, e := range b.by {
		entries = append(entries, e)
	}
	b.mu.Unlock()
	for _, e := range entries {
		e.mu.Lock()
		n := 0
		b.dropReader(ctx, e, &n)
		e.mu.Unlock()
	}
}

// readerOwnerOf is the owner a reader checks name's bot against: the account
// the binding ties to the agent's presence owner, or, with no presence since the
// start (a gone agent's bot still enabled), the owner Mattermost names on the bot
// the last Enabled listed, which the posting path had checked when it set the
// bot up (RT-6.67 step 1).
func (b *Bots) readerOwnerOf(name string) string {
	if owner := b.owner(name); owner != "" {
		return owner
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.listedOwners[name]
}

// Enabled names the agents whose bot the bridge made and Mattermost holds
// enabled (its mark, the agent's own username), with the requests it made, and
// keeps each bot's owner for readerOwnerOf (RT-6.67 step 1).
func (b *Bots) Enabled(ctx context.Context) ([]string, int, error) {
	bots, err := b.Admin.ListBots(ctx)
	n := 1 + len(bots)/200
	if err != nil {
		return nil, n, err
	}
	owners := map[string]string{}
	var names []string
	for _, bot := range bots {
		name, ok := b.markedAgent(ctx, bot)
		if !ok || bot.DeleteAt != 0 {
			continue
		}
		names = append(names, name)
		owners[name] = bot.OwnerID
	}
	b.mu.Lock()
	b.listedOwners = owners
	b.mu.Unlock()
	return names, n, nil
}

// enabledBot finds name's bot under either of its usernames (#413): enabled,
// with the bridge's plain mark for name and owned by owner, an active person;
// ErrNotEnabled otherwise. It changes nothing in Mattermost.
func (b *Bots) enabledBot(ctx context.Context, name, owner string, n *int) (core.Agent, error) {
	*n++
	human, err := b.Admin.HumanByID(ctx, owner)
	if err != nil {
		return core.Agent{}, err
	}
	if human == nil {
		return core.Agent{}, ErrNotEnabled // the owner's account is no active person
	}
	for _, user := range b.bothBotNames(name) {
		*n++
		found, err := b.Admin.FindAgent(ctx, user)
		if err != nil {
			return core.Agent{}, err
		}
		if found == nil {
			continue
		}
		*n++
		bot, err := b.Admin.BotOf(ctx, found.ID) // nil for a disabled bot
		if err != nil {
			return core.Agent{}, err
		}
		if bot != nil && bot.DeleteAt == 0 && bot.Description == Marker+name && bot.OwnerID == owner {
			return *found, nil
		}
	}
	return core.Agent{}, ErrNotEnabled
}

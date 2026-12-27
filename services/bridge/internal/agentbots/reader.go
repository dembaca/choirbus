package agentbots

import (
	"context"
	"errors"
	"fmt"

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
	if !b.CanHave(name) {
		return nil, fmt.Errorf("%q is no Mattermost username: no bot of its own", b.Prefix+name)
	}
	e := b.entry(name)
	e.mu.Lock()
	defer e.mu.Unlock()
	owner := b.owner(name)
	if owner == "" {
		return nil, b.noOwner(name)
	}
	if e.reader != nil && e.readerOwner == owner {
		return e.reader, nil
	}
	e.reader, e.readerOwner = nil, ""
	a, err := b.enabledBot(ctx, name, owner)
	if err != nil {
		return nil, err
	}
	if err := b.Admin.RevokeIssuedAs(ctx, a, ReaderTokenDescription); err != nil {
		return nil, fmt.Errorf("revoke the reader's earlier tokens: %w", err)
	}
	tok, err := b.Admin.IssueCredentialAs(ctx, a, ReaderTokenDescription)
	if err != nil {
		return nil, fmt.Errorf("mint the reader's token: %w", err)
	}
	e.reader, e.readerOwner = mm.New(b.URL, tok).As(a.ID), owner
	return e.reader, nil
}

// ForgetReader drops the reader's client after Mattermost refused its token.
func (b *Bots) ForgetReader(name string) {
	e := b.entry(name)
	e.mu.Lock()
	defer e.mu.Unlock()
	e.reader, e.readerOwner = nil, ""
}

// enabledBot finds name's bot under either of its usernames (#413): enabled,
// with the bridge's plain mark for name and owned by owner, an active person;
// ErrNotEnabled otherwise. It changes nothing in Mattermost.
func (b *Bots) enabledBot(ctx context.Context, name, owner string) (core.Agent, error) {
	human, err := b.Admin.HumanByID(ctx, owner)
	if err != nil {
		return core.Agent{}, err
	}
	if human == nil {
		return core.Agent{}, ErrNotEnabled // the owner's account is no active person
	}
	for _, user := range b.bothBotNames(name) {
		found, err := b.Admin.FindAgent(ctx, user)
		if err != nil {
			return core.Agent{}, err
		}
		if found == nil {
			continue
		}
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

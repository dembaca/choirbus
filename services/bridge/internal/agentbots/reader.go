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
// bot already enabled, owned by the account the binding names, with no setUp
// (nothing is created, enabled again or renamed) and without marking the
// agent as posting, so neither the reader nor a notice to a person keeps a
// bot alive for the sweep (RT-6.44 step 8). The client is the one the posting
// paths share: when none is held yet, the bot is found and a token minted for
// it, as client does. Its token feeds the bot's WebSocket (mm.Client.Token).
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
	if e.client != nil && e.owner == owner {
		return e.client, nil
	}
	if !e.failed.IsZero() && b.now().Sub(e.failed) < b.backoff() {
		return nil, b.backingOff(e)
	}
	a, err := b.enabledBot(ctx, name, owner)
	if err != nil {
		return nil, err
	}
	tok, err := b.mint(ctx, a)
	if err != nil {
		return nil, b.fail(e, name, err)
	}
	if e.client != nil {
		e.joined = map[string]bool{} // another owner's bot before: its joins are not this one's
	}
	e.agent, e.owner, e.client = a, owner, mm.New(b.URL, tok).As(a.ID)
	b.announce(name, botLink{&a, owner})
	return e.client, nil
}

// enabledBot finds name's bot under either of its usernames (#413): enabled,
// with the bridge's plain mark for name and owned by owner; ErrNotEnabled
// otherwise. It changes nothing in Mattermost.
func (b *Bots) enabledBot(ctx context.Context, name, owner string) (core.Agent, error) {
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

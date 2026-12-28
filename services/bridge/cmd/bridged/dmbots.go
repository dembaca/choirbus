package main

import (
	"context"
	"errors"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/agentbots"
	"github.com/dembaca/choirbus/services/bridge/internal/dmrelay"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/permission"
	"github.com/dembaca/choirbus/services/bridge/internal/persondm"
)

// readerBots gives an agent's enabled bot to the person-DM reader (RT-6.67 step 1),
// through the access that keeps no bot alive and sets none up.
type readerBots struct{ b *agentbots.Bots }

func (r readerBots) Reader(ctx context.Context, agent string) (persondm.Bot, error) {
	c, _, err := r.b.ReaderCounted(ctx, agent)
	if errors.Is(err, agentbots.ErrNotEnabled) {
		return nil, persondm.ErrNoBot
	}
	if err != nil || c == nil {
		return nil, err
	}
	return c, nil
}

func (r readerBots) Forget(agent string) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	r.b.ForgetReader(ctx, agent)
}

// ForgetIf drops and revokes the agent's reader only while bot is the client held
// (RT-6.67 step 11): a late refusal of an older client leaves a fresh one alone.
// The revoke runs off the request worker, bounded by 10 s; one that fails stays
// owed and is tried again (agentbots' pending revokes).
func (r readerBots) ForgetIf(agent string, bot persondm.Bot) {
	c, _ := bot.(*mm.Client)
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		r.b.ForgetReaderIf(ctx, agent, c)
	}()
}

func (r readerBots) Enabled(ctx context.Context) ([]string, error) {
	names, _, err := r.b.Enabled(ctx)
	return names, err
}

var _ persondm.Bot = (*mm.Client)(nil)

// permissionBots gives an agent's own bot to the permission DMs (plan B piece
// 10, RT-6.13), nil while it has none: the bridge bot posts then, with a line
// that names the agent. A nil *agentbots.Bots gives none.
type permissionBots struct{ b *agentbots.Bots }

func (p permissionBots) Bot(ctx context.Context, agent, home string) permission.Poster {
	if p.b == nil {
		return nil
	}
	if c := (ownBots{p.b}).own(ctx, agent, home); c != nil {
		return c
	}
	return nil
}

var _ permission.Poster = (*mm.Client)(nil)

// relayBots gives an agent's own bot to the DM relay (#460, RT-6.47), with no
// channel step, nil while it has none: the relay never posts as the bridge bot.
type relayBots struct{ b *agentbots.Bots }

func (r relayBots) Own(ctx context.Context, agent string) dmrelay.Poster {
	if r.b == nil {
		return nil
	}
	if c := r.b.Own(ctx, agent); c != nil {
		return c
	}
	return nil
}

var _ dmrelay.Poster = (*mm.Client)(nil)

// adminOwners reads a bot's native owner with the admin token for the DM
// relay's owner check (dmrelay.CheckedOwner): the owner's username, lower
// case, and the fields that bind the account to the person's anchor (#472),
// only for an active person; ok false for anything it cannot say.
type adminOwners struct{ c *mm.Client }

func (a adminOwners) NativeOwner(ctx context.Context, botID string) (dmrelay.Native, bool) {
	ownerID, err := a.c.BotOwner(ctx, botID)
	if err != nil {
		return dmrelay.Native{}, false
	}
	u, err := a.c.GetUser(ctx, ownerID)
	// a guest binds an account to nobody, as the carried posts' ProvenAnchor
	// refuses it (#486 review); so do a bot and a deactivated account.
	if err != nil || u.IsBot || u.Deactivated || u.Guest || u.Username == "" {
		return dmrelay.Native{}, false
	}
	return dmrelay.Native{Username: strings.ToLower(u.Username), UserID: u.ID,
		AuthService: u.AuthService, AuthData: u.AuthData}, true
}

var _ dmrelay.Owners = adminOwners{}

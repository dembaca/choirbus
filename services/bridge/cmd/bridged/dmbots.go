package main

import (
	"context"
	"errors"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/agentbots"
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

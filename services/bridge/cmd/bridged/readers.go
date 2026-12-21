package main

import (
	"context"
	"log/slog"
	"sync"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/askhint"
	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// readers are the bridge's own consumers of presence records, each made at every start.
type readers struct {
	cfg      config.Config
	log      *slog.Logger
	set      *homes.Set
	kv       *store.KV
	client   *mm.Client
	snapshot *presence.Snapshot
}

// run starts them; they end with ctx.
func (r *readers) run(ctx context.Context, wg *sync.WaitGroup, nc *nats.Conn) {
	r.members(ctx, wg, nc)
	r.hints(ctx, wg, nc)
}

// members reads the memberships the history read checks (RT-6.37, RT-6.42 step 11), through the
// bridge's own consumer made at every start: the operator's presence consumer carries only
// presence.*.*, and a restart must have every membership the stream still holds.
func (r *readers) members(ctx context.Context, wg *sync.WaitGroup, nc *nats.Conn) {
	mr := &presence.MembersReader{Log: r.log, Deliver: r.cfg.Deliver + ".members", Stream: "PRESENCE", Into: r.snapshot}
	wg.Add(1)
	go func() {
		defer wg.Done()
		if err := mr.Run(ctx, nc); err != nil && ctx.Err() == nil {
			r.log.Error("bridge: the memberships stopped", "error", err)
		}
	}()
}

// hints reads an unsigned 👍/👎 a host that pins keys dropped (#1265, RT-6.11 step 11): the host
// says so on presence.askhint.<home>.<agent>; the bridge answers once in the ask's thread with the
// link to the console's Asks page. A note for people, it approves nothing.
func (r *readers) hints(ctx context.Context, wg *sync.WaitGroup, nc *nats.Conn) {
	back := askhint.Backing{Store: r.kv, Answers: r.kv, Sink: r.client}
	poster := &askhint.Poster{Log: r.log, Console: r.cfg.ConsoleURL, Threads: back, Marks: back, Notes: back,
		ChannelID: r.set.ChannelID}
	reader := &askhint.Reader{Log: r.log, Prefix: "presence", Deliver: r.cfg.Deliver + ".askhint", Stream: "PRESENCE",
		Handle: func(ctx context.Context, d askhint.Delivery) error {
			if !r.set.Has(d.Home) { // a home this bridge does not carry has no thread of its here
				return nil
			}
			return poster.Handle(ctx, d)
		}}
	wg.Add(1)
	go func() {
		defer wg.Done()
		if err := reader.Run(ctx, nc); err != nil && ctx.Err() == nil {
			r.log.Error("bridge: the ask hints stopped", "error", err)
		}
	}()
}

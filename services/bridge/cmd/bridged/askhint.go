package main

import (
	"context"
	"log/slog"
	"sync"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/askhint"
	"github.com/dembaca/choirbus/services/bridge/internal/config"
	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// hinter reads an unsigned 👍/👎 a host that pins keys dropped (#1265, RT-6.11 step 11): the host
// says so on presence.askhint.<home>.<agent>; the bridge answers once in the ask's thread with the
// link to the console's Asks page. A note for people, it approves nothing.
type hinter struct {
	cfg    config.Config
	log    *slog.Logger
	set    *homes.Set
	kv     *store.KV
	client *mm.Client
}

// run reads the hint records until ctx ends.
func (h *hinter) run(ctx context.Context, wg *sync.WaitGroup, nc *nats.Conn) {
	back := askhint.Backing{Store: h.kv, Answers: h.kv, Sink: h.client}
	poster := &askhint.Poster{Log: h.log, Console: h.cfg.ConsoleURL, Threads: back, Marks: back, Notes: back,
		ChannelID: h.set.ChannelID}
	reader := &askhint.Reader{Log: h.log, Prefix: "presence", Deliver: h.cfg.Deliver + ".askhint", Stream: "PRESENCE",
		Handle: func(ctx context.Context, home, agent string, data []byte, at time.Time) error {
			if !h.set.Has(home) { // a home this bridge does not carry has no thread of its here
				return nil
			}
			return poster.Handle(ctx, home, agent, data, at)
		}}
	wg.Add(1)
	go func() {
		defer wg.Done()
		if err := reader.Run(ctx, nc); err != nil && ctx.Err() == nil {
			h.log.Error("bridge: the ask hints stopped", "error", err)
		}
	}()
}

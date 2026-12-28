package consumers

import (
	"context"
	"sort"
	"sync"
)

// Cuts collects, for one login, the people channels whose consumer could not start where the
// login asked (start, RT-6.65, #1524): the position after the one asked for is no longer in the
// stream (BUS dropped it, or BUS is another stream), so what the host would read back there is
// not whole. The callout names them in the channel record's "cut" when the hello asks for it.
// It is passed in the context, as Verified is, so concurrent logins each fill their own; the
// people consumers are made in parallel, hence the lock.
type Cuts struct {
	mu    sync.Mutex
	chans map[string]bool
}

type cutsKey struct{}

// WithCuts returns ctx with a new Cuts that ReconcileGoals fills in.
func WithCuts(ctx context.Context) (context.Context, *Cuts) {
	c := &Cuts{chans: map[string]bool{}}
	return context.WithValue(ctx, cutsKey{}, c), c
}

// Channels are the people channels whose start moved, sorted; empty, never nil, when none did.
func (c *Cuts) Channels() []string {
	c.mu.Lock()
	defer c.mu.Unlock()
	out := make([]string, 0, len(c.chans))
	for ch := range c.chans {
		out = append(out, ch)
	}
	sort.Strings(out)
	return out
}

// noteCut records that the start of the consumer of since key moved, when key is a channel's
// people and ctx carries a Cuts.
func noteCut(ctx context.Context, key string) {
	c, _ := ctx.Value(cutsKey{}).(*Cuts)
	ch := huChannel(key)
	if c == nil || ch == "" {
		return
	}
	c.mu.Lock()
	c.chans[ch] = true
	c.mu.Unlock()
}

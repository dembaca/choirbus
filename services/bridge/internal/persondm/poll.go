package persondm

import (
	"context"
	"errors"
	"strconv"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

func asStatus(err error, st **mm.StatusError) bool { return errors.As(err, st) }

func watermarkKey(agent string) string { return "pdm.w." + agent }

// watermark is the bot's watermark (ms), and whether one was kept.
func (h *Handler) watermark(ctx context.Context, agent string) (int64, bool, error) {
	raw, ok, err := h.State.PDM(ctx, watermarkKey(agent))
	if err != nil || !ok {
		return 0, false, err
	}
	n, err := strconv.ParseInt(string(raw), 10, 64)
	if err != nil {
		return 0, false, err
	}
	return n, true, nil
}

func (h *Handler) setWatermark(ctx context.Context, agent string, ms int64) error {
	return h.State.SetPDM(ctx, watermarkKey(agent), []byte(strconv.FormatInt(ms, 10)))
}

// poll is one bot's poll (RT-6.67 step 1): the channel list, then the posts since
// the watermark of each DM whose last post is newer, each judged in order. No
// watermark counts as now (step 3): a first start carries nothing old. The
// watermark moves past what was judged, and stays before a post whose judging
// failed, so the next poll tries it again (its seen key keeps it once).
func (h *Handler) poll(ctx context.Context, b *botState) {
	wm, ok, err := h.watermark(ctx, b.agent)
	if err != nil {
		h.warn(b, "persondm: the bot's watermark was not read; not polled", err)
		return
	}
	if !ok {
		if err := h.setWatermark(ctx, b.agent, h.now().UnixMilli()); err != nil {
			h.warn(b, "persondm: the bot's first watermark was not written", err)
		}
		return
	}
	h.take(ctx)
	channels, err := b.bot.MyChannels(ctx)
	if err != nil {
		h.pauseOn(err)
		h.warn(b, "persondm: the bot's channels were not read", err)
		return
	}
	next, held := wm, false
	for _, ch := range channels {
		if ch.Type != "D" || ch.LastPostAt <= wm || ctx.Err() != nil {
			continue
		}
		top, ok := h.pollChannel(ctx, b, ch, wm)
		next = max(next, top)
		held = held || !ok
	}
	if held || next == wm {
		return
	}
	if err := h.setWatermark(ctx, b.agent, next); err != nil {
		h.warn(b, "persondm: the bot's watermark was not written", err)
	}
}

// pollChannel judges one DM's posts since wm. It answers the newest create_at
// judged and false when the watermark must not move past wm: the read failed, or
// a post's judging failed (then top is kept below it).
func (h *Handler) pollChannel(ctx context.Context, b *botState, ch mm.Channel, wm int64) (int64, bool) {
	h.take(ctx)
	posts, err := b.bot.PostsSince(ctx, ch.ID, wm)
	if err != nil {
		h.pauseOn(err)
		h.warn(b, "persondm: a DM's posts were not read", err)
		return wm, false
	}
	top := wm
	for _, p := range posts {
		if p.CreateAt <= wm {
			continue // `since` also returns older posts edited since
		}
		if err := h.judge(ctx, b, ch.ID, p); err != nil {
			h.pauseOn(err)
			h.warn(b, "persondm: a DM was not judged; tried again at the next poll", err)
			return top, false
		}
		top = max(top, p.CreateAt)
	}
	return top, true
}

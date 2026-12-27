package persondm

import (
	"context"
	"errors"
	"net/http"
	"strconv"
	"time"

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

// startKey is the reader's first start (ms, Mattermost's clock), written once.
const startKey = "pdm.s"

// Overlap is how far before the watermark each read starts (RT-6.67 step 1): a post
// of the same millisecond, or one stored a little later than a newer one, is still
// judged; the seen keys catch the repeats. Only while the mark is younger than
// OverlapFor: the seen keys hold an hour, so a post re-read later would go twice.
const (
	Overlap    = 5 * time.Second
	OverlapFor = 10 * time.Minute
)

// startMark is a bot's first watermark (RT-6.67 step 3): the later of the bot's
// creation and the reader's first start, both on Mattermost's clock, so a first
// start carries nothing old and a bot made later loses none of its first DMs. A
// first start whose key cannot be written keeps it in memory and writes it again.
func (h *Handler) startMark(ctx context.Context, b *botState) (int64, error) {
	if h.start == 0 {
		raw, ok, err := h.State.PDM(ctx, startKey)
		if err != nil {
			return 0, err
		}
		n, perr := strconv.ParseInt(string(raw), 10, 64)
		if !ok || perr != nil {
			h.take(ctx)
			if n, err = b.bot.ServerTime(ctx); err != nil {
				return 0, err
			}
			h.startDirty = true
		}
		h.start = n
	}
	if h.startDirty {
		if err := h.State.SetPDM(ctx, startKey, []byte(strconv.FormatInt(h.start, 10))); err != nil {
			h.warn(b, "persondm: the first start was not written; kept in memory", err)
		} else {
			h.startDirty = false
		}
	}
	h.take(ctx)
	u, err := b.bot.GetUser(ctx, b.me)
	if err != nil {
		return 0, err
	}
	return max(h.start, u.CreateAt), nil
}

// mark is the bot's watermark: the one in memory once this process has one (a
// round whose write failed keeps it there and writes it again), else the bucket's,
// else the start mark.
func (h *Handler) mark(ctx context.Context, b *botState) (int64, error) {
	if b.wm > 0 {
		if b.wmDirty {
			h.writeMark(ctx, b)
		}
		return b.wm, nil
	}
	wm, ok, err := h.watermark(ctx, b.agent)
	if err != nil {
		return 0, err
	}
	if !ok {
		if wm, err = h.startMark(ctx, b); err != nil {
			return 0, err
		}
		b.wm, b.wmDirty = wm, true
		h.writeMark(ctx, b)
	}
	b.wm = wm
	return wm, nil
}

func (h *Handler) writeMark(ctx context.Context, b *botState) {
	if err := h.setWatermark(ctx, b.agent, b.wm); err != nil {
		b.wmDirty = true
		h.warn(b, "persondm: the bot's watermark was not written; kept in memory", err)
		return
	}
	b.wmDirty = false
}

// poll is one bot's poll (RT-6.67 step 1): the channel list, then the posts of each
// DM whose last post is newer, from Overlap before the watermark, each judged in
// order. The watermark moves past what was judged, never past the newest last post
// the list named (a DM written after the list is read at the next poll, its seen
// key keeping a repeat once), and stays before a post whose judging failed.
func (h *Handler) poll(ctx context.Context, b *botState) {
	wm, err := h.mark(ctx, b)
	if err != nil {
		h.failed(b, "persondm: the bot's watermark was not read; not polled", err)
		return
	}
	h.take(ctx)
	channels, err := b.bot.MyChannels(ctx)
	if err != nil {
		h.failed(b, "persondm: the bot's channels were not read", err)
		return
	}
	since := wm + 1 // an old mark: only what came after it
	if h.now().UnixMilli()-wm < OverlapFor.Milliseconds() {
		since = wm - Overlap.Milliseconds()
	}
	next, limit := wm, wm
	for _, ch := range channels {
		if ch.Type == "D" {
			limit = max(limit, ch.LastPostAt)
		}
	}
	for _, ch := range channels {
		if ch.Type != "D" || ch.LastPostAt < since || ctx.Err() != nil {
			continue
		}
		top, failAt := h.pollChannel(ctx, b, ch, since)
		next = max(next, top)
		if failAt > 0 {
			limit = min(limit, failAt-1)
		}
	}
	if next = min(next, limit); next <= wm {
		return
	}
	b.wm = next
	h.writeMark(ctx, b)
}

// pollChannel judges one DM's posts since wm. It answers the newest create_at
// judged, and the create_at the watermark must stay below (0 for none): the read
// failed, or a post's judging did.
func (h *Handler) pollChannel(ctx context.Context, b *botState, ch mm.Channel, since int64) (int64, int64) {
	h.take(ctx)
	posts, err := b.bot.PostsSince(ctx, ch.ID, since-1) // Mattermost's since is strictly after
	if err != nil {
		h.failed(b, "persondm: a DM's posts were not read", err)
		return since, since + 1
	}
	top := since
	for _, p := range posts {
		if p.CreateAt < since {
			continue // `since` also returns older posts edited since
		}
		if err := h.judge(ctx, b, ch.ID, p); err != nil {
			h.failed(b, "persondm: a DM was not judged; tried again at the next poll", err)
			return top, p.CreateAt
		}
		top = max(top, p.CreateAt)
	}
	return top, 0
}

// failed is a bot's failure: a 429 pauses every poll, a 401 (a revoked token)
// drops the bot's client so the next list reads it anew, and the rest is logged.
func (h *Handler) failed(b *botState, msg string, err error) {
	h.pauseOn(err)
	var st *mm.StatusError
	if errors.As(err, &st) && st.Status == http.StatusUnauthorized && b.bot != nil {
		h.Bots.Forget(b.agent)
		b.bot, b.retryAt = nil, time.Time{}
		h.Log.Warn("persondm: Mattermost refused the bot's token; its client is read anew", "agent", b.agent)
		return
	}
	h.warn(b, msg, err)
}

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

// botError is an error of a call with the bot's own token, as against the admin
// token's (the account proof, the membership): only a 401 of the bot's token drops
// the bot's client.
type botError struct{ err error }

func (e botError) Error() string { return e.err.Error() }
func (e botError) Unwrap() error { return e.err }

// ofBot marks err as one of the bot's own token.
func ofBot(err error) error {
	if err == nil {
		return nil
	}
	return botError{err}
}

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
				return 0, ofBot(err)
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
		return 0, ofBot(err)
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
		h.failed(b, "persondm: the bot's channels were not read", ofBot(err))
		return
	}
	since := wm + 1 // an old mark: only what came after it
	if h.mmNow().UnixMilli()-wm < OverlapFor.Milliseconds() {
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
		if b.bot == nil {
			return // the bot's token was refused: the round ends, the mark stays
		}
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
		h.failed(b, "persondm: a DM's posts were not read", ofBot(err))
		return since, since + 1
	}
	top := since
	for _, p := range posts {
		if p.CreateAt < since {
			continue // `since` also returns older posts edited since
		}
		if err := h.judge(ctx, b, ch.ID, p); err != nil {
			if h.giveUp(ctx, b, ch.ID, p, err) {
				top = max(top, p.CreateAt)
				continue
			}
			h.failed(b, "persondm: a DM was not judged; tried again at the next poll", err)
			return top, p.CreateAt
		}
		top = max(top, p.CreateAt)
	}
	return top, 0
}

// giveUp ends the tries for a post whose judging keeps failing once it is older
// than MaxAge (step 3): noted as judged, logged, the watermark past it; a post
// that would be carried no longer is anyway. A 401 of the bot's token is no such
// failure: the client is read anew.
func (h *Handler) giveUp(ctx context.Context, b *botState, channel string, p mm.Post, err error) bool {
	if h.mmNow().Sub(timeOf(p.CreateAt)) <= MaxAge || botUnauthorized(err) {
		return false
	}
	h.pauseOn(err)
	if h.busyAgain(p.ID, err) {
		return false // a 429: tried again after the pause, so `aged` can still go
	}
	// a notice that names a reason goes only to who may write: `aged` only once
	// writer said yes for this post, else nothing but the log line; the give-up
	// never waits on the notice
	if h.mayWriteSaid(p.ID) {
		if nerr := h.notify(ctx, b, channel, p.UserID, reasonAged); nerr != nil {
			h.pauseOn(nerr)
		}
	}
	h.noteDone(ctx, p.ID, "n")
	h.Log.Warn("persondm: a DM older than 24 h could not be judged; given up", "agent", b.agent,
		"post", p.ID, "error", err)
	return true
}

// busyAgain says whether a 429 on the post is tried again (BusyTries in all).
func (h *Handler) busyAgain(post string, err error) bool {
	var st *mm.StatusError
	if !asStatus(err, &st) || st.Status != http.StatusTooManyRequests {
		return false
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.busyTries == nil || len(h.busyTries) > MemoryDone {
		h.busyTries = map[string]int{}
	}
	h.busyTries[post]++
	return h.busyTries[post] < BusyTries
}

// botUnauthorized says whether Mattermost refused the bot's own token (a 401).
func botUnauthorized(err error) bool {
	var be botError
	var st *mm.StatusError
	return errors.As(err, &be) && errors.As(err, &st) && st.Status == http.StatusUnauthorized
}

// failed is a bot's failure: a 429 pauses every poll, a 401 of the bot's own token
// (a revoked token) drops the bot's client so the next list reads it anew, and the
// rest (a 401 of the admin token among them) is logged.
func (h *Handler) failed(b *botState, msg string, err error) {
	h.pauseOn(err)
	if botUnauthorized(err) && b.bot != nil {
		h.Bots.Forget(b.agent)
		b.bot, b.retryAt = nil, time.Time{}
		h.Log.Warn("persondm: Mattermost refused the bot's token; its client is read anew", "agent", b.agent)
		return
	}
	h.warn(b, msg, err)
}

package persondm

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"strings"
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

// watermark is the bot's watermark (ms), the posts above it judged already (id:
// time), and whether one was kept. The record is the mark, then `<id>@<ms>` for
// each such post, by spaces (step 1).
func (h *Handler) watermark(ctx context.Context, agent string) (int64, map[string]int64, bool, error) {
	raw, ok, err := h.State.PDM(ctx, watermarkKey(agent))
	if err != nil || !ok {
		return 0, nil, false, err
	}
	fields := strings.Fields(string(raw))
	if len(fields) == 0 {
		return 0, nil, false, errors.New("persondm: an empty watermark")
	}
	n, err := strconv.ParseInt(fields[0], 10, 64)
	if err != nil {
		return 0, nil, false, err
	}
	above := map[string]int64{}
	for _, f := range fields[1:] {
		id, at, _ := strings.Cut(f, "@")
		if ms, err := strconv.ParseInt(at, 10, 64); err == nil && id != "" {
			above[id] = ms
		}
	}
	return n, above, true, nil
}

func (h *Handler) setWatermark(ctx context.Context, agent string, ms int64, above map[string]int64) error {
	ids := make([]string, 0, len(above))
	for id := range above {
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool { return above[ids[i]] < above[ids[j]] })
	var sb strings.Builder
	sb.WriteString(strconv.FormatInt(ms, 10))
	for _, id := range ids {
		fmt.Fprintf(&sb, " %s@%d", id, above[id])
	}
	return h.State.SetPDM(ctx, watermarkKey(agent), []byte(sb.String()))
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
	wm, above, ok, err := h.watermark(ctx, b.agent)
	if err != nil {
		return 0, err
	}
	b.above = above // after a restart they count as judged, whatever their seen keys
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
	if err := h.setWatermark(ctx, b.agent, b.wm, b.above); err != nil {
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
	var holds []hold
	for _, ch := range channels {
		if ch.Type != "D" || ch.LastPostAt < since || ctx.Err() != nil {
			continue
		}
		top, held := h.pollChannel(ctx, b, ch, since)
		if b.bot == nil {
			return // the bot's token was refused: the round ends, the mark stays
		}
		next = max(next, top)
		if held.at > 0 {
			holds = append(holds, held)
		}
	}
	h.moveMark(ctx, b, h.settleMark(ctx, b, next, limit, holds))
}

// hold is what keeps a DM's posts above the watermark: a post resting (step 1),
// or at a DM whose posts were not read, the time below which all was judged.
type hold struct {
	at   int64
	post mm.Post // empty for a DM not read
}

// settleMark is the new watermark: the newest post judged, below every hold and
// the channel list's newest; while the posts judged above it are more than
// MaxAbove, the oldest resting post is given up (logged) and its DM's hold moves
// past it.
func (h *Handler) settleMark(ctx context.Context, b *botState, next, limit int64, holds []hold) int64 {
	for {
		m := next
		for _, hd := range holds {
			m = min(m, hd.at-1)
		}
		m = min(m, limit)
		if countAbove(b.above, m) <= MaxAbove {
			return m
		}
		oldest := -1
		for i, hd := range holds {
			if hd.post.ID != "" && (oldest < 0 || hd.at < holds[oldest].at) {
				oldest = i
			}
		}
		if oldest < 0 {
			return m
		}
		p := holds[oldest].post
		h.noteDone(ctx, p.ID, "n")
		delete(b.rest, p.ID)
		h.Log.Warn("persondm: too many DMs judged above a waiting one; it is given up", "agent", b.agent, "post", p.ID)
		holds[oldest] = hold{at: p.CreateAt + 1} // its DM's later posts stay above the mark
	}
}

func countAbove(above map[string]int64, mark int64) int {
	n := 0
	for _, at := range above {
		if at > mark {
			n++
		}
	}
	return n
}

// moveMark sets the watermark to next when higher, drops what it passed from the
// judged list and the rests, and writes the record when either changed.
func (h *Handler) moveMark(ctx context.Context, b *botState, next int64) {
	changed := false
	if next > b.wm {
		b.wm, changed = next, true
	}
	for id, at := range b.above {
		if at <= b.wm {
			delete(b.above, id)
			changed = true
		}
	}
	if len(b.rest) > MemoryDone {
		now := h.now()
		for id, until := range b.rest {
			if now.After(until) {
				delete(b.rest, id) // a rest that ended: judged again at once anyway
			}
		}
	}
	if changed || b.aboveDirty {
		b.aboveDirty = false
		h.writeMark(ctx, b)
	}
}

// judged notes a post judged in this round: above the mark it joins the list.
func (b *botState) judged(p mm.Post) {
	delete(b.rest, p.ID)
	if p.CreateAt > b.wm {
		if b.above == nil {
			b.above = map[string]int64{}
		}
		b.above[p.ID] = p.CreateAt
		b.aboveDirty = true
	}
}

// pollChannel judges one DM's posts since wm. It answers the newest create_at
// judged, and the create_at the watermark must stay below (0 for none): the read
// failed, or a post's judging did.
func (h *Handler) pollChannel(ctx context.Context, b *botState, ch mm.Channel, since int64) (int64, hold) {
	h.take(ctx)
	posts, err := b.bot.PostsSince(ctx, ch.ID, since-1) // Mattermost's since is strictly after
	if err != nil {
		h.failed(b, "persondm: a DM's posts were not read", ofBot(err))
		return since, hold{at: since + 1}
	}
	top := since
	for _, p := range posts {
		if p.CreateAt < since {
			continue // `since` also returns older posts edited since
		}
		if _, ok := b.above[p.ID]; ok {
			top = max(top, p.CreateAt) // judged before, a restart between
			continue
		}
		if until, ok := b.rest[p.ID]; ok && h.now().Before(until) {
			return top, hold{at: p.CreateAt, post: p} // the DM rests from this post: no request, order kept
		}
		if err := h.judge(ctx, b, ch.ID, p); err != nil {
			if h.giveUp(ctx, b, ch.ID, p, err) {
				b.judged(p)
				top = max(top, p.CreateAt)
				continue
			}
			h.failed(b, "persondm: a DM was not judged; it rests, then is tried again", err)
			if b.rest == nil {
				b.rest = map[string]time.Time{}
			}
			b.rest[p.ID] = h.now().Add(RestFor)
			return top, hold{at: p.CreateAt, post: p}
		}
		b.judged(p)
		top = max(top, p.CreateAt)
	}
	return top, hold{}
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
	if !asStatus(err, &st) || (st.Status != http.StatusTooManyRequests && st.Status < 500) {
		return false // a 429 or a 5xx is tried again a few times
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	n, _ := h.busyTries.get(post)
	h.busyTries.set(post, n+1)
	return n+1 < BusyTries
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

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
	"github.com/dembaca/choirbus/services/bridge/internal/permission"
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

// watermark is the bot's watermark (ms), the marks of its resting DMs (channel:
// ms), and whether one was kept. The record is the bot's mark, then
// `<channel>@<ms>` for each resting DM, by spaces (step 1).
func (h *Handler) watermark(ctx context.Context, agent string) (int64, map[string]int64, bool, error) {
	raw, ok, err := h.State.PDM(ctx, watermarkKey(agent))
	if err != nil || !ok {
		return 0, nil, false, err
	}
	fields := strings.Fields(string(raw))
	if len(fields) == 0 {
		return 0, nil, true, errBrokenMark
	}
	n, err := strconv.ParseInt(fields[0], 10, 64)
	if err != nil {
		return 0, nil, true, errBrokenMark
	}
	dms := map[string]int64{}
	for _, f := range fields[1:] {
		ch, at, _ := strings.Cut(f, "@")
		ms, err := strconv.ParseInt(at, 10, 64)
		if err != nil || ch == "" {
			h.warnBrokenRest(agent, f)
			continue
		}
		dms[ch] = ms
	}
	return n, dms, true, nil
}

// warnBrokenRest logs once per agent a resting DM's mark that does not read, which
// is left out.
func (h *Handler) warnBrokenRest(agent, field string) {
	h.mu.Lock()
	if h.restWarned == nil {
		h.restWarned = map[string]bool{}
	}
	first := !h.restWarned[agent]
	h.restWarned[agent] = true
	h.mu.Unlock()
	if first {
		h.Log.Warn("persondm: a resting DM's mark in the watermark record does not read; left out", "agent", agent,
			"field", field)
	}
}

// errBrokenMark is a record that does not read as a watermark.
var errBrokenMark = errors.New("persondm: the watermark record does not read")

func (h *Handler) setWatermark(ctx context.Context, agent string, ms int64, rests map[string]*dmRest) error {
	chs := make([]string, 0, len(rests))
	for ch := range rests {
		chs = append(chs, ch)
	}
	sort.Strings(chs)
	var sb strings.Builder
	sb.WriteString(strconv.FormatInt(ms, 10))
	for _, ch := range chs {
		fmt.Fprintf(&sb, " %s@%d", ch, rests[ch].mark)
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
	wm, dms, ok, err := h.watermark(ctx, b.agent)
	if errors.Is(err, errBrokenMark) {
		// a broken record: from the seen keys' hour back, logged once
		wm, ok, err = h.mmNow().Add(-SeenKeep).UnixMilli(), true, nil
		b.wmDirty = true
		h.Log.Warn("persondm: the bot's watermark record does not read; read from an hour back", "agent", b.agent)
	}
	if err != nil {
		return 0, err
	}
	b.rests = map[string]*dmRest{}
	for ch, at := range dms {
		b.rests[ch] = &dmRest{mark: at} // after a restart each is read from its own mark at once
	}
	if !ok {
		if wm, err = h.startMark(ctx, b); err != nil {
			return 0, err
		}
		b.wmDirty = true
	}
	b.wm = wm
	if b.wmDirty {
		h.writeMark(ctx, b)
	}
	return wm, nil
}

func (h *Handler) writeMark(ctx context.Context, b *botState) {
	if err := h.setWatermark(ctx, b.agent, b.wm, b.rests); err != nil {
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
	listed := map[string]bool{}
	for _, ch := range channels {
		if ch.Type == "D" {
			limit = max(limit, ch.LastPostAt)
			listed[ch.ID] = true
		}
	}
	changed := h.dropUnlisted(b, listed)
	for _, ch := range channels {
		if ch.Type != "D" || ctx.Err() != nil {
			continue
		}
		top, read, _ := h.pollDM(ctx, b, ch, since, wm)
		if b.bot == nil {
			return // the bot's token was refused: the round ends, the mark stays
		}
		next = max(next, top)
		changed = changed || read
	}
	changed = h.boundRests(ctx, b) || changed
	if next = min(next, limit); next > wm {
		b.wm, changed = next, true
	}
	if changed {
		h.writeMark(ctx, b)
	}
}

// dmRest is a DM that rests (step 1): its own mark, before its first waiting
// post, and the time its rest ends; what its last read found waiting, in memory
// only: the first post (its id and author), whether step 5 said yes for it, and
// how many (0: no read yet).
type dmRest struct {
	mark  int64
	until time.Time
	first mm.Post
	said  bool
	posts int
}

// saidYes says whether step 5 said yes for the post as the first waiting one of
// this rest; none of no rest.
func (r *dmRest) saidYes(post string) bool {
	return r != nil && r.said && r.first.ID == post
}

// readFrom is where the DM is read from now: a resting one from its own mark, any
// other from since. False for no request at all: its rest is not over, or it holds
// nothing newer.
func (h *Handler) readFrom(b *botState, ch mm.Channel, since int64) (int64, bool) {
	if r := b.rests[ch.ID]; r != nil {
		return r.mark + 1, !h.now().Before(r.until)
	}
	if ch.LastPostAt < since {
		return 0, false
	}
	if floor, ok := b.floors.get(ch.ID); ok && floor >= since {
		return floor + 1, true // a DM given up: not read again below where it was
	}
	return since, true
}

// pollDM reads one DM: a resting one from its own mark once its rest is over, no
// request before; any other from the bot's mark. A post whose judging fails, or
// a DM that cannot be read, makes the DM rest from there; a DM caught up rests no
// more. It answers the newest post judged (all before it in the DM are, so the
// bot's mark may pass it), whether the DM's rest changed, and whether it was read.
func (h *Handler) pollDM(ctx context.Context, b *botState, ch mm.Channel, since, wm int64) (int64, bool, bool) {
	from, due := h.readFrom(b, ch, since)
	if !due {
		return 0, false, false
	}
	r := b.rests[ch.ID]
	top, wait, readErr := h.pollChannel(ctx, b, ch, from)
	switch {
	case readErr:
		// not readable: it rests at its mark, which does not move; a first rest at the
		// bot's mark (wm), never before it (the overlap's posts are judged already)
		if r != nil {
			r.until = h.now().Add(RestFor)
			return 0, false, false
		}
		b.rests[ch.ID] = &dmRest{mark: max(from-1, wm), until: h.now().Add(RestFor)}
		return 0, true, false
	case wait != nil:
		wait.said = wait.said || r.saidYes(wait.first.ID)
		b.rests[ch.ID] = wait
		return top, r == nil || r.mark != wait.mark, true
	case r != nil:
		delete(b.rests, ch.ID) // caught up: read from the bot's mark again
		return top, true, true
	}
	return top, false, true
}

// dropUnlisted drops the rests of DMs the channel list no longer names.
func (h *Handler) dropUnlisted(b *botState, listed map[string]bool) bool {
	changed := false
	for ch := range b.rests {
		if !listed[ch] {
			delete(b.rests, ch)
			changed = true
		}
	}
	return changed
}

// boundRests gives up resting DMs past MaxRests (nextGivenUp), each with a log line
// and, as a give-up by age, the notice `full` to who may write. None at the
// bridge's end: the record keeps them for the next start.
func (h *Handler) boundRests(ctx context.Context, b *botState) bool {
	changed := false
	for len(b.rests) > MaxRests && ctx.Err() == nil {
		ch := h.nextGivenUp(b)
		r := b.rests[ch]
		var posts any = r.posts
		if r.posts == 0 {
			posts = "unknown" // never read
		} else {
			h.leave(ctx, b, ch, r.first, reasonFull, r.said)
		}
		h.Log.Warn("persondm: too many DMs rest; one is given up", "agent", b.agent, "channel", ch,
			"posts", posts)
		b.floors.set(ch, r.mark+1) // its first waiting post is given up
		delete(b.rests, ch)
		changed = true
	}
	return changed
}

// nextGivenUp is the resting DM to give up next: the oldest whose first waiting
// post has no yes of writer (none read yet counts so), else the oldest. A restart
// loses the yeses, but the first poll reads every DM again before boundRests.
func (h *Handler) nextGivenUp(b *botState) string {
	oldest := map[bool]string{} // by writer's yes
	for ch, r := range b.rests {
		o := b.rests[oldest[r.said]]
		if o == nil || r.mark < o.mark || r.mark == o.mark && ch < oldest[r.said] {
			oldest[r.said] = ch
		}
	}
	if ch, ok := oldest[false]; ok {
		return ch
	}
	return oldest[true]
}

// pollChannel reads one DM's posts from since and judges each in order. It
// answers the newest post judged, the DM's rest from the post whose judging failed
// (nil if none; the posts after it wait, their order kept), and whether the DM
// could not be read.
func (h *Handler) pollChannel(ctx context.Context, b *botState, ch mm.Channel, since int64) (int64, *dmRest, bool) {
	h.take(ctx)
	posts, err := b.bot.PostsSince(ctx, ch.ID, since-1) // Mattermost's since is strictly after
	if err != nil {
		h.failed(b, "persondm: a DM's posts were not read", ofBot(err))
		return 0, nil, true
	}
	top := since
	for i, p := range posts {
		if p.CreateAt < since {
			continue // `since` also returns older posts edited since
		}
		if err := h.judge(ctx, b, ch.ID, p); err != nil {
			if h.giveUp(ctx, b, ch.ID, p, err) {
				top = max(top, p.CreateAt)
				continue
			}
			h.failed(b, "persondm: a DM was not judged; it rests, then is tried again", err)
			h.claimBehind(ctx, ch.ID, posts[i+1:])
			return top, &dmRest{mark: p.CreateAt - 1, until: h.now().Add(RestFor),
				first: mm.Post{ID: p.ID, UserID: p.UserID}, said: h.mayWriteSaid(p.ID), posts: 1 + h.waiting(b, posts[i+1:])}, false
		}
		top = max(top, p.CreateAt)
	}
	return top, nil, false
}

// waiting is how many of the posts behind a resting one are still to judge.
func (h *Handler) waiting(b *botState, behind []mm.Post) int {
	n := 0
	for _, p := range behind {
		if !dropped(p, b.me) && !h.isDone(p.ID) {
			n++
		}
	}
	return n
}

// claimBehind notes the prompt answers among the posts waiting behind a resting
// one as judged now: the prompt's claim on them may have lapsed by their turn. A
// yes from an edited post waits for its turn, which tells the person.
func (h *Handler) claimBehind(ctx context.Context, channel string, waiting []mm.Post) {
	for _, p := range waiting {
		if !permission.EditedYes(p) && h.claimed(channel, p) {
			h.noteDone(ctx, p.ID, "n")
		}
	}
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
	h.leave(ctx, b, channel, p, reasonAged, h.mayWriteSaid(p.ID))
	h.Log.Warn("persondm: a DM older than 24 h could not be judged; given up", "agent", b.agent,
		"post", p.ID, "error", err)
	return true
}

// leave notes a post given up as judged and tells its author why. A notice that
// names a reason goes only to who may write: only once writer said yes for this
// post (said), else nothing but the caller's log line; the give-up never waits on
// it, so one that fails is logged and not tried again.
func (h *Handler) leave(ctx context.Context, b *botState, channel string, p mm.Post, reason string, said bool) {
	if said {
		if err := h.notify(ctx, b, channel, p.UserID, reason); err != nil {
			h.pauseOn(err)
			h.Log.Warn("persondm: the notice of a DM given up was not posted", "agent", b.agent,
				"channel", channel, "reason", reason, "error", err)
		}
	}
	h.noteDone(ctx, p.ID, "n")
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

package persondm

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"regexp"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// mmID is a Mattermost id: 26 characters of a-z and 0-9.
var mmID = regexp.MustCompile(`^[a-z0-9]{26}$`)

// dropped says a post is none the reader judges (RT-6.67 step 4): the bot's own,
// a system post (the DM with the bot's creator holds one from the start), a
// deleted one, a webhook's or one with override_username, a malformed one. Edits
// and reactions never come as new posts past the watermark.
func dropped(p mm.Post, me string) bool {
	if p.UserID == me || p.Type != "" || p.DeleteAt != 0 {
		return true
	}
	if !mmID.MatchString(p.ID) || !mmID.MatchString(p.UserID) || (p.RootID != "" && !mmID.MatchString(p.RootID)) {
		return true
	}
	_, a := p.Props["from_webhook"]
	_, b := p.Props["override_username"]
	return a || b
}

func gone(err error) bool {
	var st *mm.StatusError
	return errors.As(err, &st) && st.Status == http.StatusNotFound
}

// judge decides one post of a bot's DM (RT-6.67 steps 4 to 9 and 12) and carries it
// or tells the person why not. An error is a failure to retry at the next poll.
// Only what a prompt claims comes before who may write: everyone else gets
// `other`, wherever they write.
func (h *Handler) judge(ctx context.Context, b *botState, channel string, p mm.Post) error {
	u, ok, err := h.person(ctx, b, p)
	if err != nil || !ok {
		return err
	}
	if h.Claims != nil && h.Claims.Claims(channel, p) {
		// a prompt's answer: the permission handler carries it once (step 7); noted,
		// so a later read (the overlap, a prompt's close passed) leaves it too
		h.noteDone(ctx, p.ID, "n")
		return nil
	}
	anchor, ok, err := h.writer(ctx, b, channel, p)
	if err != nil || !ok {
		return err
	}
	h.wroteYes(p.ID)
	if !h.within(b.agent, p.UserID) { // step 8, also for the lines under the bot's posts
		if p.RootID != "" {
			h.noteDone(ctx, p.ID, "n") // over the limit, a reply gets no line
			return nil
		}
		return h.handled(ctx, b, channel, p, reasonLimit)
	}
	if reason := h.notCarried(b.agent, p); reason != "" {
		return h.handled(ctx, b, channel, p, reason) // decided without the root
	}
	// the root read comes after the limits: they bound the root reads per account
	if line, err := h.rootLine(ctx, b, p); err != nil || line != "" {
		if err != nil {
			return err
		}
		return h.answerLine(ctx, b, channel, p, line)
	}
	return h.carry(ctx, b, channel, p, u, anchor)
}

// unreadTooLong notes a failed membership read for the post and says whether the
// first one is more than UnreadFor ago.
func (h *Handler) unreadTooLong(post string) bool {
	now := h.now()
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.unread == nil || len(h.unread) > MemoryDone {
		h.unread = map[string]time.Time{}
	}
	first, ok := h.unread[post]
	if !ok {
		h.unread[post] = now
		return false
	}
	return now.Sub(first) > UnreadFor
}

// errUnread is a membership read that failed within UnreadPause, not asked again.
var errUnread = errors.New("persondm: the membership read failed lately")

// unreadPair is the failure kept for the home and account, if within UnreadPause.
func (h *Handler) unreadPair(key string) error {
	h.mu.Lock()
	defer h.mu.Unlock()
	if c, ok := h.unreadPairs[key]; ok && h.now().Sub(c.at) < UnreadPause {
		return fmt.Errorf("%w: %s", errUnread, c.v.Error())
	}
	return nil
}

// failedPair keeps a failed membership read for the home and account.
func (h *Handler) failedPair(key string, err error) error {
	h.mu.Lock()
	h.unreadPairs = put(h.unreadPairs, key, cached[error]{err, h.now()})
	h.mu.Unlock()
	return err
}

// wroteYes notes that writer said yes for the post (giveUp's `aged`).
func (h *Handler) wroteYes(post string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.writers == nil || len(h.writers) > MemoryDone {
		h.writers = map[string]bool{}
	}
	h.writers[post] = true
}

func (h *Handler) mayWriteSaid(post string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.writers[post]
}

// notCarried is the reason a post of one who may write is not carried whatever its
// root (step 3 and 9): `aged`, `gone`, `nohost`; "" else.
func (h *Handler) notCarried(agent string, p mm.Post) string {
	if h.mmNow().Sub(timeOf(p.CreateAt)) > MaxAge {
		return reasonAged
	}
	if state := h.agentState(agent); state == reasonGone || state == reasonNoHost {
		return state
	}
	return ""
}

// writer is the proven anchor of a person who may write to the agent (steps 5 and
// 6); false after the notice `other` for anyone else. A membership read that failed
// for a while (429, 5xx, the network) is an error: no notice, the next poll judges
// the post again.
func (h *Handler) writer(ctx context.Context, b *botState, channel string, p mm.Post) (string, bool, error) {
	anchor, err := h.anchor(ctx, p.UserID)
	if err != nil {
		return "", false, err
	}
	if anchor == "" {
		// bound to nobody, a guest, or no admin token: never carried as "-" (step 6)
		return "", false, h.handled(ctx, b, channel, p, reasonOther)
	}
	may, err := h.mayWrite(ctx, b.agent, anchor, p.UserID)
	if err != nil {
		if !h.unreadTooLong(p.ID) {
			return "", false, err
		}
		// a membership that cannot be read for UnreadFor: the neutral notice
		h.Log.Warn("persondm: the membership could not be read for too long; answered `other`",
			"agent", b.agent, "post", p.ID, "error", err)
		return "", false, h.handled(ctx, b, channel, p, reasonOther)
	}
	if !may {
		return "", false, h.handled(ctx, b, channel, p, reasonOther)
	}
	return anchor, true, nil
}

// person is the post's author when the post is a person's new one to judge: not
// dropped (step 4), not seen yet, by an account that is no bot (the agents' DM
// relay, RT-6.47, stays apart) and still there.
func (h *Handler) person(ctx context.Context, b *botState, p mm.Post) (mm.User, bool, error) {
	if dropped(p, b.me) {
		return mm.User{}, false, nil
	}
	if h.isDone(p.ID) {
		return mm.User{}, false, nil
	}
	if _, seen, err := h.Seen.DMPost(ctx, p.ID); err != nil || seen {
		return mm.User{}, false, err
	}
	u, err := h.user(ctx, b, p.UserID)
	if gone(err) {
		return u, false, nil
	}
	return u, err == nil && !u.IsBot, err
}

// carry is the steps for a person who may write: the age, the host, the limits,
// then the publish, the seen key and the notice's key cleared.
func (h *Handler) carry(ctx context.Context, b *botState, channel string, p mm.Post, u mm.User, anchor string) error {
	var files any = p.FileCount
	if len(p.FileIDs) > 0 {
		files = p.FileIDs
	}
	data, err := inbound.EncodePost(inbound.PostBody{Text: p.Message, Name: u.Username, MM: p.ID,
		MMRoot: p.RootID, Files: files})
	if err != nil {
		return err
	}
	subject := h.BusPrefix + ".hu.dm." + b.agent + "." + inbound.SenderToken(anchor)
	if err := h.Publisher.Publish(subject, data); err != nil {
		return err
	}
	h.noteDone(ctx, p.ID, carriedValue(b.agent, channel))
	h.count(b.agent, p.UserID)
	if p.FileCount > 0 || len(p.FileIDs) > 0 {
		m := store.DMFileMark{Agent: b.agent, Channel: channel, At: h.now()}
		h.markFiles(ctx, b, p, m)
	}
	h.noteCarried(ctx, b.agent, anchor, p, channel) // the agent may reply for 24 h (step 11)
	h.Log.Info("persondm: a person's DM was carried", "agent", b.agent, "post", p.ID, "subject", subject)
	if h.agentState(b.agent) == reasonAway {
		// once per absence: the key stays until a DM reaches the agent fresh; the
		// post is out, so a notice that failed is not tried again
		if err := h.notify(ctx, b, channel, p.UserID, reasonAway); err != nil {
			h.pauseOn(err)
		}
	} else {
		h.clearNotice(ctx, b.agent, p.UserID)
	}
	return nil
}

// markFiles writes a carried DM's file mark (step 10). A full index refuses it,
// logged once while it stays full; the text is out, its files are refused.
func (h *Handler) markFiles(ctx context.Context, b *botState, p mm.Post, m store.DMFileMark) {
	err := h.State.MarkDMFile(ctx, p.ID, m)
	full := errors.Is(err, store.ErrDMFilesFull)
	switch {
	case err == nil:
		h.filesFull = false
	case full && h.filesFull:
	case full:
		h.filesFull = true
		h.Log.Warn("persondm: the index of the DM file marks is full; the files of new DMs are refused until "+
			"older marks pass their 14 days", "agent", b.agent)
	default:
		h.Log.Warn("persondm: a carried DM's file mark was not written; its files will be refused",
			"agent", b.agent, "post", p.ID, "error", err)
	}
}

// carriedValue is a carried post's seen value, which the file rule reads.
func carriedValue(agent, channel string) string { return "c " + agent + " " + channel }

// handled notes a post that is not carried and sends the person its notice.
func (h *Handler) handled(ctx context.Context, b *botState, channel string, p mm.Post, reason string) error {
	h.Log.Info("persondm: a person's DM was not carried", "agent", b.agent, "post", p.ID, "reason", reason)
	if err := h.notify(ctx, b, channel, p.UserID, reason); err != nil {
		if h.noticeTried(p.ID) < NoticeTries {
			return err // a notice that failed for a while: the post is judged again
		}
		h.pauseOn(err)
		h.Log.Warn("persondm: a notice failed too often; the post is left", "agent", b.agent, "post", p.ID, "error", err)
	}
	h.noteDone(ctx, p.ID, "n")
	return nil
}

// noticeTried counts one failed notice for the post and answers the count.
func (h *Handler) noticeTried(post string) int {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.tries == nil || len(h.tries) > MemoryDone {
		h.tries = map[string]int{}
	}
	h.tries[post]++
	return h.tries[post]
}

// noteDone notes a judged post: in memory first, so a seen key that cannot be
// written repeats no line or notice while the bridge runs, then in the seen bucket
// (`c <agent> <channel>` carried, `n` only answered), which holds over a restart.
func (h *Handler) noteDone(ctx context.Context, post, value string) {
	h.mu.Lock()
	if h.done == nil {
		h.done = map[string]bool{}
	}
	if !h.done[post] {
		h.done[post] = true
		h.doneList = append(h.doneList, post)
		for len(h.doneList) > MemoryDone {
			delete(h.done, h.doneList[0])
			h.doneList = h.doneList[1:]
		}
	}
	h.mu.Unlock()
	if err := h.Seen.MarkDMPost(ctx, post, value); err != nil {
		h.Log.Warn("persondm: a DM's seen key was not written; kept in memory", "post", post, "error", err)
	}
}

func (h *Handler) isDone(post string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.done[post]
}

// answerLine posts the line for a reply under a post of the agent's bot that is no
// DM (step 7), in that reply's thread.
func (h *Handler) answerLine(ctx context.Context, b *botState, channel string, p mm.Post, line string) error {
	h.take(ctx)
	if _, err := b.bot.CreateQuiet(ctx, channel, line, p.RootID, h.noticeProps()); err != nil {
		err = ofBot(err)
		return err
	}
	h.noteDone(ctx, p.ID, "n")
	h.count(b.agent, p.UserID)
	return nil
}

// rootLine reads a reply's root from Mattermost (step 7), so the decision holds
// after a restart: "" when the reply is carried, its thread kept: its root is not
// the bot's (the person's own post), or it is the bot's in this same DM and either
// one of the bridge's notices (prop `<prefix>dm_notice`) or an agent's reply (prop
// `<prefix>dm_reply`). Else the line the person gets: under a notice of another DM
// to write a new message, under any other post of the bot (a prompt, open or
// closed, a note) that no prompt is open.
func (h *Handler) rootLine(ctx context.Context, b *botState, p mm.Post) (string, error) {
	if p.RootID == "" {
		return "", nil
	}
	h.take(ctx)
	root, err := b.bot.PostByID(ctx, p.RootID)
	err = ofBot(err)
	if err != nil {
		return "", err
	}
	if root.UserID != b.me {
		return "", nil
	}
	_, reply := root.Props[h.PropsPrefix+"dm_reply"]
	_, notice := root.Props[h.PropsPrefix+"dm_notice"]
	switch {
	case (reply || notice) && root.ChannelID == p.ChannelID:
		return "", nil
	case notice:
		return TextReplyToNotice, nil
	}
	return TextNoPrompt, nil
}

// agentState is the agent's state for a DM by its presence (steps 9 and 12):
// gone (none within the keep time), nohost (no `person_dm`), away (not fresh), or "".
func (h *Handler) agentState(agent string) string {
	info, ok := h.Presence.Get(agent)
	now := h.Presence.ServerNow()
	switch {
	case !ok || now.Sub(info.At) > h.keep():
		return reasonGone
	case !info.PersonDM:
		return reasonNoHost
	case !presence.Fresh(info, now, FreshWindow):
		return reasonAway
	}
	return ""
}

// user reads the post's author with the bot's token (its is_bot, its username),
// kept CacheFor.
func (h *Handler) user(ctx context.Context, b *botState, account string) (mm.User, error) {
	h.mu.Lock()
	c, ok := h.users[account]
	h.mu.Unlock()
	if ok && h.now().Sub(c.at) < CacheFor {
		return c.v, nil
	}
	h.take(ctx)
	u, err := b.bot.GetUser(ctx, account)
	err = ofBot(err)
	if err != nil {
		return u, err
	}
	h.mu.Lock()
	h.users = put(h.users, account, cached[mm.User]{u, h.now()})
	h.mu.Unlock()
	return u, nil
}

// anchor is the account's proven anchor (step 6): the prompts' proof read
// uncached, its result kept CacheFor, so a second DM within that uses it and a
// later one reads again.
func (h *Handler) anchor(ctx context.Context, account string) (string, error) {
	if h.Prover == nil {
		return "", nil
	}
	h.mu.Lock()
	c, ok := h.anchors[account]
	h.mu.Unlock()
	if ok && h.now().Sub(c.at) < CacheFor {
		return c.v, nil
	}
	if err := h.wait(ctx); err != nil { // a reply's bound (RT-6.67 step 11)
		return "", err
	}
	a, err := h.Prover.AnchorOf(ctx, account, false)
	if err != nil || a == "" {
		return "", err // an empty anchor is read again next time, never held
	}
	h.mu.Lock()
	h.anchors = put(h.anchors, account, cached[string]{a, h.now()})
	h.mu.Unlock()
	return a, nil
}

// mayWrite says whether the person could mention the agent (step 5): its attested
// owner, or a member of its attested home's Mattermost channel, read fresh (kept
// CacheFor). The attestation is the newest kept, its expiry aside: an agent away
// longer than the record's 15 minutes still has its owner, and one gone with its
// bot still enabled tells its owner `gone`, everyone else `other`. A clear "no member" is false; a read that failed
// for a while is an error.
func (h *Handler) mayWrite(ctx context.Context, agent, anchor, account string) (bool, error) {
	att, ok := h.Attest.Get(agent)
	if !ok {
		// an agent away longer than its record's 15 minutes, or gone with its bot
		// still enabled: the last record kept names its owner and home
		att, ok = h.Attest.Last(agent)
	}
	if !ok {
		return false, nil
	}
	if anchor == att.Owner {
		return true, nil
	}
	if h.Members == nil || h.Homes == nil || !att.HasHome || att.Home == "" {
		return false, nil
	}
	key := agent + "/" + att.Home + "/" + account
	h.mu.Lock()
	c, ok := h.members[key]
	h.mu.Unlock()
	if ok && h.now().Sub(c.at) < CacheFor {
		return c.v, nil
	}
	pair := att.Home + "/" + account
	if err := h.unreadPair(pair); err != nil {
		return false, err // asked again after UnreadPause, not at every round
	}
	cid, err := h.Homes.ChannelID(ctx, att.Home)
	if err != nil {
		h.pauseOn(err)
		if h.homeGone(err) {
			return false, nil // no membership
		}
		return false, h.failedPair(pair, err) // a refused token, a 5xx, a timeout, a cancel: tried again
	}
	if err := h.wait(ctx); err != nil { // a reply's bound (RT-6.67 step 11)
		return false, err
	}
	member, err := h.Members.Member(ctx, cid, account)
	if err != nil {
		h.pauseOn(err)
		return false, h.failedPair(pair, err) // a refused token, a 5xx, a timeout, a cancel: tried again
	}
	h.mu.Lock()
	h.members = put(h.members, key, cached[bool]{member, h.now()})
	h.mu.Unlock()
	return member, nil
}

// homeGone says ChannelID's error means the home has no channel for good: a 404,
// a home the bridge does not carry or knows no channel of, or a channel more open
// than the home, those only once the homes are read to their end. Every other
// error (a refused token, a 5xx, a timeout, a cancel) is tried again.
func (h *Handler) homeGone(err error) bool {
	if !h.Homes.CaughtUp() {
		return false
	}
	var st *mm.StatusError
	if errors.As(err, &st) {
		return st.Status == http.StatusNotFound
	}
	return errors.Is(err, homes.ErrNoHome) || errors.Is(err, homes.ErrNoChannel) || errors.Is(err, homes.ErrOpenChannel)
}

// transientOnly is err when it is one that passes (a 429, a 5xx, the network),
// nil for a clear answer: that one reads as no membership.
func transientOnly(err error) error {
	var st *mm.StatusError
	if errors.As(err, &st) {
		if st.Status == http.StatusTooManyRequests || st.Status >= 500 {
			return err
		}
		return nil
	}
	var ne net.Error
	if errors.As(err, &ne) || errors.Is(err, context.DeadlineExceeded) {
		return err
	}
	return nil
}

// put sets one cache entry; a cache past 1,024 entries starts over.
func put[T any](m map[string]cached[T], k string, v cached[T]) map[string]cached[T] {
	if m == nil || len(m) > 1024 {
		m = map[string]cached[T]{}
	}
	m[k] = v
	return m
}

// allow counts one carry against the limits (step 8): PerAccount a minute per agent
// and account, PerAgent a minute per agent.
func (h *Handler) within(agent, account string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	now := h.now()
	if h.rates == nil || len(h.rates) > 4096 {
		h.rates = map[string][]time.Time{} // a minute's counts at most are lost
	}
	ka, kp := "a "+agent, "p "+agent+" "+account
	a, p := recent(h.rates[ka], now), recent(h.rates[kp], now)
	h.rates[ka], h.rates[kp] = a, p
	return len(a) < PerAgent && len(p) < PerAccount
}

// count counts one post toward the limits: only one carried or answered with a
// line, once (a repeat, a notice `aged` or `gone` counts nothing).
func (h *Handler) count(agent, account string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.rates == nil {
		h.rates = map[string][]time.Time{}
	}
	now := h.now()
	ka, kp := "a "+agent, "p "+agent+" "+account
	h.rates[ka], h.rates[kp] = append(h.rates[ka], now), append(h.rates[kp], now)
}

func recent(list []time.Time, now time.Time) []time.Time {
	out := list[:0]
	for _, t := range list {
		if now.Sub(t) < time.Minute {
			out = append(out, t)
		}
	}
	return out
}

func timeOf(ms int64) time.Time { return time.UnixMilli(ms) }

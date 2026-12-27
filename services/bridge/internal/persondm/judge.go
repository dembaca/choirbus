package persondm

import (
	"context"
	"errors"
	"net/http"
	"regexp"
	"time"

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
func (h *Handler) judge(ctx context.Context, b *botState, channel string, p mm.Post) error {
	u, ok, err := h.person(ctx, b, p)
	if err != nil || !ok {
		return err
	}
	if h.Claims != nil && h.Claims.Claims(channel, p) {
		return nil // a prompt's answer: the permission handler carries it once (step 7)
	}
	anchor, err := h.anchor(ctx, p.UserID)
	if err != nil {
		return err
	}
	if anchor == "" {
		// bound to nobody, a guest, or no admin token: never carried as "-" (step 6)
		return h.handled(ctx, b, channel, p, reasonOther)
	}
	if !h.mayWrite(ctx, b.agent, anchor, p.UserID) {
		// everyone else gets `other` wherever they write, under a prompt or a notice too
		return h.handled(ctx, b, channel, p, reasonOther)
	}
	if line, err := h.rootLine(ctx, b, p); err != nil || line != "" {
		if err != nil {
			return err
		}
		return h.answerLine(ctx, b, channel, p, line)
	}
	return h.carry(ctx, b, channel, p, u, anchor)
}

// person is the post's author when the post is a person's new one to judge: not
// dropped (step 4), not seen yet, by an account that is no bot (the agents' DM
// relay, RT-6.47, stays apart) and still there.
func (h *Handler) person(ctx context.Context, b *botState, p mm.Post) (mm.User, bool, error) {
	if dropped(p, b.me) {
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
	if h.now().Sub(timeOf(p.CreateAt)) > MaxAge {
		return h.handled(ctx, b, channel, p, reasonAged)
	}
	state := h.agentState(b.agent)
	if state == reasonGone || state == reasonNoHost {
		return h.handled(ctx, b, channel, p, state)
	}
	if !h.allow(b.agent, p.UserID) {
		return h.handled(ctx, b, channel, p, reasonLimit)
	}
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
	if err := h.Seen.MarkDMPost(ctx, p.ID, carriedValue(b.agent, channel)); err != nil {
		h.Log.Warn("persondm: a carried DM's seen key was not written; the host drops a repeat", "agent", b.agent,
			"error", err)
	}
	if p.FileCount > 0 || len(p.FileIDs) > 0 {
		m := store.DMFileMark{Agent: b.agent, Channel: channel, At: h.now()}
		if err := h.State.MarkDMFile(ctx, p.ID, m); err != nil {
			h.Log.Warn("persondm: a carried DM's file mark was not written; its files will be refused",
				"agent", b.agent, "post", p.ID, "error", err)
		}
	}
	h.noteCarried(ctx, b.agent, anchor, p, channel) // the agent may reply for 24 h (step 11)
	h.clearNotice(ctx, b.agent, p.UserID)
	h.Log.Info("persondm: a person's DM was carried", "agent", b.agent, "post", p.ID, "subject", subject)
	if state == reasonAway {
		h.notify(ctx, b, channel, p.UserID, reasonAway)
	}
	return nil
}

// carriedValue is a carried post's seen value, which the file rule reads.
func carriedValue(agent, channel string) string { return "c " + agent + " " + channel }

// handled notes a post that is not carried and sends the person its notice.
func (h *Handler) handled(ctx context.Context, b *botState, channel string, p mm.Post, reason string) error {
	h.Log.Info("persondm: a person's DM was not carried", "agent", b.agent, "post", p.ID, "reason", reason)
	h.notify(ctx, b, channel, p.UserID, reason)
	return h.Seen.MarkDMPost(ctx, p.ID, "n")
}

// answerLine posts the line for a reply under a post of the agent's bot that is no
// DM (step 7), in that reply's thread.
func (h *Handler) answerLine(ctx context.Context, b *botState, channel string, p mm.Post, line string) error {
	h.take(ctx)
	if _, err := b.bot.CreateQuiet(ctx, channel, line, p.RootID, h.noticeProps()); err != nil {
		return err
	}
	return h.Seen.MarkDMPost(ctx, p.ID, "n")
}

// rootLine reads a reply's root from Mattermost (step 7), so the decision holds
// after a restart: "" when the reply is carried (its root is the person's own post,
// or the agent's reply through `persondm`, prop `<prefix>dm_reply`); else the line the
// person gets: under one of the bridge's notices to write a new message, under any
// other post of the bot (a prompt, open or closed, a note) that no prompt is open.
func (h *Handler) rootLine(ctx context.Context, b *botState, p mm.Post) (string, error) {
	if p.RootID == "" {
		return "", nil
	}
	h.take(ctx)
	root, err := b.bot.PostByID(ctx, p.RootID)
	if err != nil {
		return "", err
	}
	if root.UserID != b.me {
		return "", nil
	}
	if _, ok := root.Props[h.PropsPrefix+"dm_reply"]; ok {
		return "", nil
	}
	if _, ok := root.Props[h.PropsPrefix+"dm_notice"]; ok {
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
	h.take(ctx)
	a, err := h.Prover.AnchorOf(ctx, account, false)
	if err != nil {
		return "", err
	}
	h.mu.Lock()
	h.anchors = put(h.anchors, account, cached[string]{a, h.now()})
	h.mu.Unlock()
	return a, nil
}

// mayWrite says whether the person could mention the agent (step 5): its attested
// owner, or a member of its attested home's Mattermost channel, read fresh (kept
// CacheFor). A membership that cannot be read is no membership.
func (h *Handler) mayWrite(ctx context.Context, agent, anchor, account string) bool {
	att, ok := h.Attest.Get(agent)
	if !ok {
		return false
	}
	if anchor == att.Owner {
		return true
	}
	if h.Members == nil || h.Homes == nil || !att.HasHome || att.Home == "" {
		return false
	}
	key := agent + "/" + att.Home + "/" + account
	h.mu.Lock()
	c, ok := h.members[key]
	h.mu.Unlock()
	if ok && h.now().Sub(c.at) < CacheFor {
		return c.v
	}
	cid, err := h.Homes.ChannelID(ctx, att.Home)
	if err != nil {
		return false
	}
	h.take(ctx)
	member, err := h.Members.Member(ctx, cid, account)
	if err != nil {
		return false
	}
	h.mu.Lock()
	h.members = put(h.members, key, cached[bool]{member, h.now()})
	h.mu.Unlock()
	return member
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
func (h *Handler) allow(agent, account string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	now := h.now()
	if h.rates == nil || len(h.rates) > 4096 {
		h.rates = map[string][]time.Time{} // a minute's counts at most are lost
	}
	ka, kp := "a "+agent, "p "+agent+" "+account
	a, p := recent(h.rates[ka], now), recent(h.rates[kp], now)
	if len(a) >= PerAgent || len(p) >= PerAccount {
		h.rates[ka], h.rates[kp] = a, p
		return false
	}
	h.rates[ka], h.rates[kp] = append(a, now), append(p, now)
	return true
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

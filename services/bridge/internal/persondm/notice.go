package persondm

import (
	"context"
	"encoding/json"
)

// The notices' reasons (RT-6.67 step 12).
const (
	reasonOther  = "other"  // not the owner or a home member, unbound, a guest, no admin token
	reasonNoHost = "nohost" // the agent's last presence lacks person_dm
	reasonAway   = "away"   // carried; the agent is away
	reasonGone   = "gone"   // no presence within the keep time
	reasonLimit  = "limit"
	reasonAged   = "aged"
	reasonFull   = "full" // its DM was given up past MaxRests
)

// The fixed texts the agent's bot posts in the DM (RT-6.67 steps 7 and 12). The
// owner and the home's members see the reason; everyone else always TextOther,
// whether the agent runs or not.
const (
	TextOther  = "This message was not delivered: you cannot write to this agent here."
	TextNoHost = "Not delivered: the agent's session cannot take direct messages yet. " +
		"Mention it in its home channel instead."
	TextAway  = "Delivered. The agent is away and reads it when it comes back."
	TextGone  = "Not delivered: the agent has not been on the bus for a long time."
	TextLimit = "Not delivered: too many messages in a minute. Wait a minute and write again."
	TextAged  = "Messages older than 24 h were not delivered."
	TextFull  = "A message of yours was not delivered: too many direct messages were waiting for this agent. " +
		"Messages you sent after it may be missing too. Write again in a few minutes."
	// TextReplyToNotice answers a reply under one of these notices.
	TextReplyToNotice = "Write a new message: a reply here reaches nobody."
	// TextNoPrompt answers a reply under a prompt that is no longer open (or any other
	// post of the agent's bot that is no DM reply).
	TextNoPrompt = "No open permission prompt here: it was answered or closed, or is more than 24 h old."
)

var texts = map[string]string{reasonOther: TextOther, reasonNoHost: TextNoHost, reasonAway: TextAway,
	reasonGone: TextGone, reasonLimit: TextLimit, reasonAged: TextAged,
	reasonFull: TextFull}

// note is a notice's key's value: the reason and when it went out (ms).
type note struct {
	Reason string `json:"reason"`
	At     int64  `json:"at"`
}

func noticeKey(agent, account string) string { return "pdm.n." + agent + "." + account }

func (h *Handler) noticeProps() map[string]any {
	return map[string]any{h.PropsPrefix + "dm_notice": true}
}

// notify sends the person the notice of reason once (RT-6.67 step 12): again only
// when the reason changed or after NoticeAgain. The key is in the bridge's bucket,
// so it holds over a restart; a bucket that refuses keeps it in memory. A notice
// goes with set_online=false, so it leaves the bot's status as the bridge set it.
func (h *Handler) notify(ctx context.Context, b *botState, channel, account, reason string) error {
	key := noticeKey(b.agent, account)
	last, ok := h.lastNotice(ctx, key)
	now := h.now()
	if ok && last.Reason == reason && now.Sub(timeOf(last.At)) < NoticeAgain && !h.backSince(b.agent, reason, last) {
		return nil
	}
	h.take(ctx)
	if _, err := b.bot.CreateQuiet(ctx, channel, texts[reason], "", h.noticeProps()); err != nil {
		if t := transientOnly(err); t != nil || botUnauthorized(ofBot(err)) {
			return ofBot(err) // a 429, a 5xx, the network, a refused token: tried again
		}
		h.warn(b, "persondm: a notice to a person was not posted", err)
		return nil
	}
	n := note{Reason: reason, At: now.UnixMilli()}
	raw, _ := json.Marshal(n)
	if err := h.State.SetPDM(ctx, key, raw); err != nil {
		h.remember(key, n)
	}
	return nil
}

// backSince says whether an `away` notice's absence ended: the agent was fresh
// after it went (seen at a list of bots), so the next absence tells again.
func (h *Handler) backSince(agent, reason string, last note) bool {
	if reason != reasonAway {
		return false
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.freshAt[agent].After(timeOf(last.At))
}

// lastNotice is the notice last sent for key, from the bucket, else from memory.
func (h *Handler) lastNotice(ctx context.Context, key string) (note, bool) {
	raw, ok, err := h.State.PDM(ctx, key)
	if err == nil && ok {
		var n note
		if json.Unmarshal(raw, &n) == nil {
			return n, true
		}
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	n, ok := h.notes[key]
	return n, ok
}

// remember keeps a notice in memory, the oldest dropped past MemoryNotes.
func (h *Handler) remember(key string, n note) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.notes == nil {
		h.notes = map[string]note{}
	}
	if _, ok := h.notes[key]; !ok {
		h.noteList = append(h.noteList, key)
	}
	h.notes[key] = n
	for len(h.noteList) > MemoryNotes {
		delete(h.notes, h.noteList[0])
		h.noteList = h.noteList[1:]
	}
}

// clearNotice drops the notice's key after a carried DM.
func (h *Handler) clearNotice(ctx context.Context, agent, account string) {
	key := noticeKey(agent, account)
	if err := h.State.DeletePDM(ctx, key); err != nil {
		h.Log.Warn("persondm: a notice's key was not deleted", "agent", agent, "error", err)
	}
	h.mu.Lock()
	delete(h.notes, key)
	h.mu.Unlock()
}

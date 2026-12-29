package permission

import (
	"context"
	"fmt"
	"regexp"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/nats-io/nats.go"
)

// Run polls the open prompts' DMs until ctx ends. One prompt's failure is
// logged (throttled) and retried at its next poll; it never stops the loop.
func (h *Handler) Run(ctx context.Context) {
	tick := h.Tick
	if tick == 0 {
		tick = time.Second
	}
	t := time.NewTicker(tick)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			h.Poll(ctx)
			h.Publish(ctx)
		}
	}
}

// interval is how long after a poll the next one is due: FastEvery in the
// prompt's first FastFor, then SlowEvery.
func interval(opened, now time.Time) time.Duration {
	if now.Sub(opened) < FastFor {
		return FastEvery
	}
	return SlowEvery
}

type due struct {
	k key
	p *prompt
}

// Poll polls each prompt that is due, once.
func (h *Handler) Poll(ctx context.Context) {
	now := h.now()
	h.mu.Lock()
	h.expireLocked()
	var list []due
	for k, p := range h.open {
		if p.pending || now.Before(p.next) {
			continue
		}
		p.next = now.Add(interval(p.opened, now))
		list = append(list, due{k, p})
	}
	h.mu.Unlock()
	// One read per (poster, DM): prompts that share a DM and a bot take the posts
	// since the oldest of them, and each filters what is its own.
	type group struct {
		poster Poster
		dm     string
	}
	var order []group
	groups := map[group][]due{}
	for _, d := range list {
		g := group{d.p.poster, d.p.dm}
		if _, ok := groups[g]; !ok {
			order = append(order, g)
		}
		groups[g] = append(groups[g], d)
	}
	for _, g := range order {
		if ctx.Err() != nil {
			return
		}
		ds := groups[g]
		since := ds[0].p.createAt
		for _, d := range ds[1:] {
			since = min(since, d.p.createAt)
		}
		posts, readErr := g.poster.PostsSince(ctx, g.dm, since)
		for _, d := range ds {
			if ctx.Err() != nil {
				return
			}
			err := readErr
			if err == nil {
				err = h.pollOne(ctx, d.k, d.p, posts)
				h.markRead(d.p, posts, err)
			}
			if err != nil && ctx.Err() == nil {
				h.warn("poll "+d.k.agent+"/"+d.k.id, "permission: a prompt's DM was not carried; retrying",
					"agent", d.k.agent, "error", err)
			}
		}
	}
}

func (h *Handler) isSeen(p *prompt, reaction bool, k string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	if reaction {
		return p.seenReactions[k]
	}
	return p.seenPosts[k]
}

func (h *Handler) markSeen(p *prompt, reaction bool, k string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if reaction {
		p.seenReactions[k] = true
	} else {
		p.seenPosts[k] = true
	}
}

// answerRE is a top-level answer for the prompt id: "yes <id>" or "no <id>".
func answerRE(id string) *regexp.Regexp {
	return regexp.MustCompile(`(?i)^\s*(y|yes|n|no)\s+` + regexp.QuoteMeta(id) + `\s*$`)
}

// pollOne carries what is the prompt's answer among posts, the DM's posts
// since this prompt (or an older one sharing the DM).
func (h *Handler) pollOne(ctx context.Context, k key, p *prompt, posts []mm.Post) error {
	re := answerRE(k.id)
	subject := h.BusPrefix + ".hu.dm." + k.agent + "." + inbound.SenderToken(p.anchor)
	var firstErr error
	keep := func(err error) {
		if err != nil && firstErr == nil {
			firstErr = err
		}
	}
	promptSeen := false
	for _, post := range posts {
		if post.ID == p.post {
			promptSeen = true
			keep(h.carryReactions(ctx, k, p, subject, post))
			continue
		}
		if !h.takes(ctx, k, re, p, post) {
			continue
		}
		keep(h.carryPost(ctx, k, p, subject, post))
	}
	if !promptSeen {
		// Mattermost moves a post's update_at when it gets a reaction, so the since read
		// holds the prompt then; should a server not, its reactions are read from the post.
		post, err := p.poster.PostByID(ctx, p.post)
		keep(err)
		if err == nil {
			keep(h.carryReactions(ctx, k, p, subject, post))
		}
	}
	return firstErr
}

// carryPost carries a post the prompt takes (carryOne), held as being carried from
// before the account's read to the end (holdPost). A yes the poll read before its edit
// is not carried once the person was told that the edit's yes does not count.
func (h *Handler) carryPost(ctx context.Context, k key, p *prompt, subject string, post mm.Post) error {
	release, held := h.holdPost(p, post)
	if !held {
		h.Log.Info("permission: a yes whose edit was told not to count is not carried", "agent", k.agent,
			"post", post.ID)
		return nil
	}
	defer release()
	return h.carryOne(ctx, k, p, subject, "post", post.ID, func() (*nats.Msg, error) {
		// the post's Mattermost times in the header (RT-6.13 step 7), never in the body
		data, err := inbound.EncodePost(inbound.PostBody{Text: post.Message, Name: p.name, MM: post.ID,
			MMRoot: post.RootID, Files: post.FileCount})
		return &nats.Msg{Data: data, Header: inbound.DMHeader(post)}, err
	}, false, post.ID)
}

// carryReactions carries the prompt's person's reactions on the prompt post, each
// once; it answers the first error.
func (h *Handler) carryReactions(ctx context.Context, k key, p *prompt, subject string, post mm.Post) error {
	var firstErr error
	for _, r := range post.Reactions {
		if r.UserID != p.account {
			continue
		}
		ek := r.UserID + ":" + r.EmojiName
		if h.isSeen(p, true, ek) {
			continue
		}
		if err := h.carryOne(ctx, k, p, subject, "reaction", p.post, func() (*nats.Msg, error) {
			data, err := inbound.EncodeReaction(inbound.ReactionBody{Emoji: r.EmojiName, Name: p.name, MM: p.post}, true)
			return &nats.Msg{Data: data}, err
		}, true, ek); err != nil && firstErr == nil {
			firstErr = err
		}
	}
	return firstErr
}

// takes says whether a post other than the prompt is its answer to carry now
// (RT-6.13 step 7). A yes counts only from a post that was never edited, a no
// also after an edit: an edited yes is not carried and not marked seen, so a
// later edit into a no is, and the person gets the line that it does not count.
func (h *Handler) takes(ctx context.Context, k key, re *regexp.Regexp, p *prompt, post mm.Post) bool {
	switch {
	case post.UserID != p.account || post.CreateAt <= p.createAt || post.DeleteAt != 0 || post.Type != "" ||
		isWebhook(post) || h.isSeen(p, false, post.ID):
		return false
	case !answers(re, p, post):
		h.Log.Debug("permission: a post in the DM is no answer; left in Mattermost", "agent", k.agent)
		return false
	case EditedYes(post):
		h.editedYesLine(ctx, k, p, post)
		return false
	}
	return true
}

// editedYesLine sends the person EditedYesText under the prompt, through the
// Teller the person-DM reader shares, so once per post and edit across both and a
// restart; one that failed is tried again at the next poll.
func (h *Handler) editedYesLine(ctx context.Context, k key, p *prompt, post mm.Post) {
	posted, err := h.teller().Tell(ctx, post, func(ctx context.Context, text string) error {
		_, err := p.poster.Create(ctx, p.dm, text, p.post, nil)
		return err
	})
	if err != nil {
		h.warn("edited "+k.agent, "permission: the line on an edited yes was not posted; retrying",
			"agent", k.agent, "error", err)
		return
	}
	if posted {
		h.Log.Info("permission: a yes from an edited post was not carried", "agent", k.agent, "post", post.ID)
	}
}

// answers is the predicate of a prompt's answer, shared by the poll and Claims
// (RT-6.13 step 7, RT-6.67 step 7): the prompt's person's post after the prompt,
// in its thread or a top-level "yes <id>" / "no <id>".
func answers(re *regexp.Regexp, p *prompt, post mm.Post) bool {
	if post.UserID != p.account || post.CreateAt <= p.createAt {
		return false
	}
	return post.RootID == p.post || (post.RootID == "" && re.MatchString(post.Message))
}

// ClosedClaims is how long a closed prompt still claims the answers written before
// its close (RT-6.67 step 7): the person-DM reader may read such a post after the
// prompt closed, and it is the prompt's, carried or not, never a DM. "Before its
// close" is Mattermost's time: the newest post this handler's poll read in the DM
// while the prompt was open (its readTo), so the bridge's clock never meets a
// post's create_at.
const ClosedClaims = 5 * time.Minute

type closedPrompt struct {
	p  *prompt
	at time.Time
}

// markRead notes the newest create_at of posts, read and judged without an error,
// as the prompt's readTo (Mattermost's time; Claims after its close).
func (h *Handler) markRead(p *prompt, posts []mm.Post, err error) {
	if err != nil {
		return
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	for _, post := range posts {
		p.readTo = max(p.readTo, post.CreateAt)
	}
}

// closedLocked remembers a prompt that closed (h.mu held).
func (h *Handler) closedLocked(k key, p *prompt) {
	if p.pending {
		return
	}
	if h.closed == nil {
		h.closed = map[key]closedPrompt{}
	}
	now := h.now()
	for old, c := range h.closed { // pruned at every close, not only by Claims
		if now.Sub(c.at) > ClosedClaims {
			delete(h.closed, old)
		}
	}
	h.closed[k] = closedPrompt{p, now}
}

// OpenIDs are the ids of the agent's open prompts (being posted or posted, not yet
// answered or closed): an agent's reply to a person's DM may not name one (RT-6.67
// step 11).
func (h *Handler) OpenIDs(agent string) []string {
	h.mu.Lock()
	defer h.mu.Unlock()
	var out []string
	for k := range h.open {
		if k.agent == agent { // one still being posted too
			out = append(out, k.id)
		}
	}
	return out
}

// Claims says whether a prompt in the DM dm claims post as its answer, so the
// person-DM reader leaves it to this handler, which carries it once (RT-6.67
// step 7): an open prompt, or one closed within ClosedClaims for a post written
// before its close. A prompt still being posted claims nothing yet. A yes from an
// edited post (EditedYes) is claimed with or without a prompt, also after a
// restart, and carried by none.
func (h *Handler) Claims(dm string, post mm.Post) bool {
	if EditedYes(post) {
		return true
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.openClaimsLocked(dm, post) || h.closedClaimsLocked(dm, post)
}

// openClaimsLocked says whether a posted open prompt in the DM dm claims post; under h.mu.
func (h *Handler) openClaimsLocked(dm string, post mm.Post) bool {
	for k, p := range h.open {
		if !p.pending && p.dm == dm && answers(answerRE(k.id), p, post) {
			return true
		}
	}
	return false
}

// closedClaimsLocked says whether a prompt in the DM dm, closed within ClosedClaims,
// claims post written before its close, and drops the prompts closed longer ago; under h.mu.
func (h *Handler) closedClaimsLocked(dm string, post mm.Post) bool {
	now := h.now()
	for k, c := range h.closed {
		if now.Sub(c.at) > ClosedClaims {
			delete(h.closed, k)
			continue
		}
		read := post.CreateAt <= c.p.readTo || c.p.seenPosts[post.ID] // seen: carried, whatever readTo
		if c.p.dm == dm && read && answers(answerRE(k.id), c.p, post) {
			return true
		}
	}
	return false
}

// Carried says whether a prompt in the DM dm, open or closed within ClosedClaims,
// carried post or is carrying it now (RT-6.13 step 7): a yes counts only from a post
// never edited, a no always, and one carried as the poll read it before its edit
// counted then, so the person-DM reader sends no line on it (RT-6.67 step 7).
func (h *Handler) Carried(dm string, post mm.Post) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.openCarriedLocked(dm, post.ID) || h.closedCarriedLocked(dm, post.ID)
}

// openCarriedLocked says whether an open prompt in the DM dm carried post or is
// carrying it now; under h.mu.
func (h *Handler) openCarriedLocked(dm, post string) bool {
	for _, p := range h.open {
		if p.dm == dm && p.carriedLocked(post) {
			return true
		}
	}
	return false
}

// closedCarriedLocked says whether a prompt in the DM dm, closed within ClosedClaims,
// carried post; under h.mu.
func (h *Handler) closedCarriedLocked(dm, post string) bool {
	now := h.now()
	for _, c := range h.closed {
		if now.Sub(c.at) <= ClosedClaims && c.p.dm == dm && c.p.carriedLocked(post) {
			return true
		}
	}
	return false
}

func (p *prompt) carriedLocked(post string) bool {
	return p.seenPosts[post] || p.carrying[post]
}

// holdPost notes that the poll carries post from now, before the account's read and
// the publish, so Carried holds it while the carry runs; under the Teller's lock,
// which the person-DM reader holds while it asks Carried and sends its line
// (Teller.TellUnless). False for a yes once a line on an edit of the post went out:
// a yes counts only from a post never edited, and the person was told so; a no
// always counts. The returned release drops the note once the carry ended (markSeen
// keeps a carried one).
func (h *Handler) holdPost(p *prompt, post mm.Post) (func(), bool) {
	held := h.teller().Hold(post.ID, yesRE.MatchString(post.Message), func() {
		h.mu.Lock()
		defer h.mu.Unlock()
		if p.carrying == nil {
			p.carrying = map[string]bool{}
		}
		p.carrying[post.ID] = true
	})
	return func() {
		h.mu.Lock()
		defer h.mu.Unlock()
		delete(p.carrying, post.ID)
	}, held
}

// noteJudged writes a carried post's judged key for the person-DM reader
// (Judged), which then leaves it whatever an edit makes of it later; a key that
// was not written is logged, and Carried still holds it in memory.
func (h *Handler) noteJudged(ctx context.Context, k key, post string) {
	if h.Judged == nil {
		return
	}
	if err := h.Judged.MarkDMPost(ctx, post, "n"); err != nil {
		h.Log.Warn("permission: a carried answer's judged key was not written; kept in memory",
			"agent", k.agent, "post", post, "error", err)
	}
}

func isWebhook(p mm.Post) bool {
	_, a := p.Props["from_webhook"]
	_, b := p.Props["override_username"]
	return a || b
}

// carryOne publishes one answer, once its account still binds the prompt's
// anchor, and marks it carried only after the publish succeeded.
func (h *Handler) carryOne(ctx context.Context, k key, p *prompt, subject, what, mmID string,
	encode func() (*nats.Msg, error), reaction bool, seenKey string) error {
	anchor, err := h.anchorOf(ctx, p.home, p.account, true)
	if err != nil {
		return fmt.Errorf("the account was not read: %w", err)
	}
	if anchor != p.anchor {
		h.mu.Lock()
		first := !p.warnedAnchor
		p.warnedAnchor = true
		h.mu.Unlock()
		if first {
			h.Log.Warn("permission: the account no longer binds the prompt's person; not carried",
				"agent", k.agent)
		}
		return nil
	}
	msg, err := encode()
	if err != nil {
		return err
	}
	msg.Subject = subject
	if err := h.Publisher.PublishMsg(msg); err != nil {
		return err
	}
	h.markSeen(p, reaction, seenKey)
	if !reaction {
		h.noteJudged(ctx, k, mmID)
	}
	h.mu.Lock()
	p.answered = true
	if p.anchor == p.owner {
		h.touchLocked(k.agent, p.owner)
	}
	h.mu.Unlock()
	h.Log.Info("permission: an answer was carried", "agent", k.agent, "what", what,
		"post", mmID, "subject", subject)
	return nil
}

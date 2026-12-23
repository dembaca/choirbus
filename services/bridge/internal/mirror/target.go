package mirror

// Replies and reactions (RT-6.42 step 13, ADR-014 phase 5): an agent's reply in a
// person's Mattermost thread, or its reaction on a Mattermost post, that it
// sent over NATS naming the post by its Mattermost id (`mm_root`, `mm_ref`).
// The bridge reads the post with
// its own bot's token and writes the reply or reaction there only when the
// post is in the home's channel, not deleted, an ordinary post, no webhook's,
// and a person's or the sending agent's own linked bot's (its ask from
// before). Anything else is logged and nothing is written.

import (
	"context"
	"errors"
	"strconv"
	"strings"
)

// Target is a Mattermost post a message names by its id, with what the
// check needs of it and of its author.
type Target struct {
	ID, ChannelID, RootID, Type string
	DeleteAt                    int64
	Webhook                     bool   // from_webhook or override_username in its props
	AuthorName                  string // the author's username
	AuthorBot                   bool   // Mattermost's is_bot of the author
	Why                         string // set on a refusal: the reason the agent is told (#1304)
	Code                        string // set with Why: the reason's code in a report (report.go)
}

// ThreadRoot is the root a reply to the post goes under: Mattermost threads
// have one level, so a reply to a reply joins its thread.
func (t Target) ThreadRoot() string {
	if t.RootID != "" {
		return t.RootID
	}
	return t.ID
}

// Targets reads a Mattermost post by id with the bridge bot's token
// (mm.Client.Target). An error that carries an HTTP status below 500 (and not
// 429) is a refusal; any other is retried.
type Targets interface {
	Target(ctx context.Context, postID string) (Target, error)
}

// SeqRef names a message by its stream sequence for the reaction counts.
func SeqRef(seq uint64) string { return strconv.FormatUint(seq, 10) }

// MMRef names a Mattermost post by its id for the reaction counts; it never
// looks like a sequence.
func MMRef(post string) string { return "m" + post }

// whyNoTarget is the one reason an agent is told for a named post that does not
// exist, is deleted, cannot be read or is in another channel (#1435): telling them
// apart would say that a post id exists elsewhere. The log keeps the exact one.
const whyNoTarget = "the post is not in this channel or cannot be read"

// target checks the Mattermost post `id` a message of sender names: ok only
// when it may be written to (above). linked is the Mattermost username of
// the sender's proven bot (Links.ShownAs), "" when none is proven. An error
// is a read that may pass (a 401, a 5xx, a 429, the network): the reader tries the
// message again; every other refusal is logged and skips the message.
func (m *Mirror) target(ctx context.Context, channelID, sender, linked, id string) (Target, bool, error) {
	refuse := func(code, why string, args ...any) (Target, bool, error) {
		m.Log.Warn("bridge: a reply or reaction naming a Mattermost post is not written",
			append([]any{"home", m.Home, "agent", sender, "post", id, "why", why}, args...)...)
		if code == CodeTargetUnreadable {
			why = whyNoTarget
		}
		return Target{Why: why, Code: code}, false, nil
	}
	if m.Targets == nil {
		return refuse(CodeTargetUnreadable, "no post lookup")
	}
	t, err := m.Targets.Target(ctx, id)
	if err != nil {
		if transient(err) || tokenInvalid(err) {
			return Target{}, false, err
		}
		return refuse(CodeTargetUnreadable, "not readable", "error", err)
	}
	switch {
	case t.ID != id:
		return refuse(CodeTargetUnreadable, "another post came back")
	case t.ChannelID != channelID:
		return refuse(CodeTargetUnreadable, "a post of another channel")
	case t.DeleteAt != 0:
		return refuse(CodeTargetUnreadable, "deleted")
	case t.Type != "":
		return refuse(CodeTargetNotOrdinary, "not an ordinary post")
	case t.Webhook:
		return refuse(CodeTargetWebhook, "a webhook's post")
	case t.AuthorBot && (linked == "" || !strings.EqualFold(t.AuthorName, linked)):
		own, err := m.ownCopy(ctx, sender, t.ID)
		if err != nil {
			return Target{}, false, err
		}
		if !own {
			return refuse(CodeTargetBot, "a bot's post, not the sender's own and not a copy of this home's")
		}
	}
	return t, true, nil
}

// ownCopy says whether the Mattermost post `id` is this bridge's own copy of a
// message of this home (#1304): the store's way back from the post to its
// sequence names one, and that sequence's entry names the post again. A new
// agent of the same person can then continue a thread whose root an earlier
// agent's bot wrote; on NATS every agent of the home may answer that message
// (`root`), so the check protects nothing there. A prop on the post proves
// nothing, the bridge's own record does. An ask of another agent stays refused:
// its thread is where a person answers it (ask.go). A failed read is returned,
// so the message is tried again.
func (m *Mirror) ownCopy(ctx context.Context, sender, id string) (bool, error) {
	seq, ok, err := m.Store.Seq(ctx, m.Home, id)
	if err != nil || !ok {
		return false, err
	}
	p, ok, err := m.Store.Post(ctx, m.Home, seq)
	if err != nil || !ok {
		return false, err
	}
	if p.ID != id || p.Reaction {
		return false, nil
	}
	if p.Asker == "" {
		// An ask stored before #1265 has no Asker but keeps its answers (#654): it counts
		// as another agent's ask. An ask without alternatives from before stays a rest.
		return len(p.Answers) == 0, nil
	}
	return p.Asker == sender, nil
}

// tokenInvalid says Mattermost refused the bridge's token (401): it says nothing about
// the post, so the read is tried again, as a write is. A 403 is about the post and final.
func tokenInvalid(err error) bool {
	var st interface{ HTTPStatus() int }
	return errors.As(err, &st) && st.HTTPStatus() == 401
}

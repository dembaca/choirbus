package persondm

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// The agent's reply to a person's DM (RT-6.67 step 11): a request on
// <req>.persondm.<agent>, {"op":"reply","to":<anchor>,"text":…,"root":<post id>}.
const (
	// ReplyWindow is how long after the person's last carried DM the agent may reply;
	// past it the way to the person is ask_human.
	ReplyWindow = 24 * time.Hour
	// MaxReplyText is the most characters a reply's text may have.
	MaxReplyText = 16000
	// maxPostText is Mattermost's own limit on a post, so a defused text never fails there.
	maxPostText = 16383
	// RepliesPerMinute is how many replies one agent may post in a sliding minute.
	RepliesPerMinute = 6
	// replyDoneKeep is how long a posted reply's answer is kept for a resent request.
	replyDoneKeep = 10 * time.Minute
)

// The refusals the agent reads (RT-6.67 step 11).
var (
	errNoDM = errors.New("this person has no DM to this agent carried within 24 h: write to them with ask_human")
	errAged = errors.New("this person's last DM to this agent is more than 24 h old: write to them with ask_human")
	errBind = errors.New("the account that wrote this DM is no longer bound to this person: no reply is posted")
	errRoot = errors.New("root is no post of this person's DM with this agent's bot")
	errRate = fmt.Errorf("more than %d replies to people a minute: wait and send again", RepliesPerMinute)
	errBot  = errors.New("the agent's own bot is not enabled: no reply is posted")
)

// anchorRE is the login service's anchor (presence attestAnchorRE).
var anchorRE = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)

// lastDM is the key `pdm.l.<agent>.<anchor hash>` in the bridge's bucket: the
// person's last DM carried to the agent, which account wrote it in which DM and when
// (ms, the post's time). The carry writes it; a reply reads it and, past
// ReplyWindow, deletes it. A key no reply reads stays until the next carried DM
// overwrites it: the bridge may not list the bucket's keys, and there is one key
// per agent and person who wrote to it (its owner and its home's members).
type lastDM struct {
	Anchor  string `json:"anchor"`
	Account string `json:"account"`
	Channel string `json:"channel"`
	At      int64  `json:"at"`
}

// lastKey is the key of an agent's last carried DM of anchor: a hash, since an
// anchor's "." is no key character; the value names the anchor itself.
func lastKey(agent, anchor string) string {
	sum := sha256.Sum256([]byte(anchor))
	return "pdm.l." + agent + "." + hex.EncodeToString(sum[:16])
}

// noteCarried writes the key a reply needs (RT-6.67 step 11) after a carried DM.
func (h *Handler) noteCarried(ctx context.Context, agent, anchor string, p mm.Post, channel string) {
	raw, _ := json.Marshal(lastDM{Anchor: anchor, Account: p.UserID, Channel: channel, At: p.CreateAt})
	if err := h.State.SetPDM(ctx, lastKey(agent, anchor), raw); err != nil {
		h.Log.Warn("persondm: a carried DM's reply key was not written; the agent's reply will be refused",
			"agent", agent, "post", p.ID, "error", err)
	}
}

type replyRequest struct {
	Op   string `json:"op"`
	To   string `json:"to"`
	Text string `json:"text"`
	Root string `json:"root"`
}

// replyDone is a reply request's answer, kept so a resent request posts nothing twice.
type replyDone struct {
	pending bool
	post    string
	at      time.Time
}

// Reply is the piece of the kind "persondm" (RT-6.67 step 11): the agent's reply to
// a person who wrote to it. The agent is the subject's last token, never a body
// field. It is posted by the agent's own bot through the reader's access (never the
// bridge bot, never an access that keeps the bot alive), with set_online=false and
// the mark `<prefix>dm_reply`, so the person's reply under it is carried.
func (h *Handler) Reply(ctx context.Context, agent string, req requests.Request) ([]requests.Reply, error) {
	p, err := decodeReply(req.Payload)
	if err != nil {
		return nil, err
	}
	body, err := replyText(p.Text)
	if err != nil {
		return nil, err
	}
	key := agent + "\x00" + req.Request
	d, err := h.reserveReply(key)
	if err != nil {
		return nil, err
	}
	if !d.pending {
		return replyResult(d.post)
	}
	post, err := h.reply(ctx, agent, p, body)
	h.settleReply(key, d, post, err)
	if err != nil {
		h.Log.Info("persondm: an agent's reply was refused", "agent", agent, "reason", err.Error())
		return nil, err
	}
	h.Log.Info("persondm: an agent's reply was posted", "agent", agent, "post", post)
	return replyResult(post)
}

func decodeReply(raw json.RawMessage) (replyRequest, error) {
	var p replyRequest
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&p); err != nil || dec.More() || p.Op != "reply" {
		return p, errors.New(`a reply's payload is {"op":"reply","to","text","root"}`)
	}
	if !anchorRE.MatchString(p.To) {
		return p, errors.New("to is no person's anchor")
	}
	if p.Root != "" && !mmID.MatchString(p.Root) {
		return p, errors.New("root is no Mattermost post id")
	}
	return p, nil
}

// replyText checks the text and protects it as every text for people: links
// guarded, mentions defused (linkguard.Finished follows in mm.Client's post).
func replyText(s string) (string, error) {
	switch {
	case !utf8.ValidString(s):
		return "", errors.New("text is not valid UTF-8")
	case strings.TrimSpace(s) == "":
		return "", errors.New("text is empty")
	case utf8.RuneCountInString(s) > MaxReplyText:
		return "", fmt.Errorf("text is longer than %d characters", MaxReplyText)
	}
	out := mirror.DefuseMentions(linkguard.Guard(s))
	if utf8.RuneCountInString(out) > maxPostText {
		return "", fmt.Errorf("text is longer than %d characters once its links and mentions are made safe", maxPostText)
	}
	return out, nil
}

func replyResult(post string) ([]requests.Reply, error) {
	out, err := json.Marshal(struct {
		V    int    `json:"v"`
		Post string `json:"post"`
	}{1, post})
	if err != nil {
		return nil, err
	}
	return []requests.Reply{{Result: out}}, nil
}

// reply checks the rules and posts: the limit, a DM of that person carried to this
// agent within ReplyWindow, the account still binding the anchor (the carry's 10 s
// rule), the root in that DM.
func (h *Handler) reply(ctx context.Context, agent string, p replyRequest, body string) (string, error) {
	if !h.allowReply(agent) {
		return "", errRate
	}
	last, err := h.lastDM(ctx, agent, p.To)
	if err != nil {
		return "", err
	}
	anchor, err := h.anchor(ctx, last.Account)
	if err != nil {
		return "", err
	}
	if anchor != p.To {
		return "", errBind
	}
	bot, err := h.Bots.Reader(ctx, agent)
	if err != nil || bot == nil {
		return "", errBot
	}
	h.take(ctx)
	me, err := bot.Me(ctx)
	if err != nil {
		h.pauseOn(err)
		return "", err
	}
	root, err := h.replyRoot(ctx, bot, me, last, p.Root)
	if err != nil {
		return "", err
	}
	h.take(ctx)
	post, err := bot.CreateQuiet(ctx, last.Channel, body, root, map[string]any{h.PropsPrefix + "dm_reply": true})
	h.pauseOn(err)
	return post, err
}

// lastDM reads the person's last DM carried to the agent; one past ReplyWindow is
// deleted and refused with ask_human as the way.
func (h *Handler) lastDM(ctx context.Context, agent, anchor string) (lastDM, error) {
	key := lastKey(agent, anchor)
	raw, ok, err := h.State.PDM(ctx, key)
	if err != nil {
		return lastDM{}, err
	}
	var l lastDM
	if !ok || json.Unmarshal(raw, &l) != nil || l.Anchor != anchor || !mmID.MatchString(l.Account) ||
		!mmID.MatchString(l.Channel) {
		return lastDM{}, errNoDM
	}
	if h.now().Sub(timeOf(l.At)) > ReplyWindow {
		if err := h.State.DeletePDM(ctx, key); err != nil {
			h.Log.Warn("persondm: an old reply key was not deleted", "agent", agent, "error", err)
		}
		return lastDM{}, errAged
	}
	return l, nil
}

// replyRoot is the thread the reply goes under: none, or the thread of a post of
// that same DM whose root is the person's own post or an earlier reply of the agent
// (`<prefix>dm_reply`); a root in another DM, a notice or a prompt is refused.
func (h *Handler) replyRoot(ctx context.Context, bot Bot, me string, last lastDM, id string) (string, error) {
	if id == "" {
		return "", nil
	}
	p, err := h.postOf(ctx, bot, id)
	if err != nil {
		return "", err
	}
	if p.ChannelID == last.Channel && p.RootID != "" {
		if p, err = h.postOf(ctx, bot, p.RootID); err != nil {
			return "", err
		}
	}
	if p.ChannelID != last.Channel || p.DeleteAt != 0 || p.RootID != "" {
		return "", errRoot
	}
	if _, mark := p.Props[h.PropsPrefix+"dm_reply"]; p.UserID != last.Account && (p.UserID != me || !mark) {
		return "", errRoot
	}
	return p.ID, nil
}

// postOf reads a post with the agent's bot; one it cannot see is no root.
func (h *Handler) postOf(ctx context.Context, bot Bot, id string) (mm.Post, error) {
	h.take(ctx)
	p, err := bot.PostByID(ctx, id)
	if gone(err) {
		return p, errRoot
	}
	h.pauseOn(err)
	return p, err
}

// allowReply takes one reply of the agent's minute.
func (h *Handler) allowReply(agent string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	now := h.now()
	if h.replies == nil || len(h.replies) > 4096 {
		h.replies = map[string][]time.Time{}
	}
	kept := recent(h.replies[agent], now)
	if len(kept) >= RepliesPerMinute {
		h.replies[agent] = kept
		return false
	}
	h.replies[agent] = append(kept, now)
	return true
}

// reserveReply starts a request's reply, or gives the one it already has.
func (h *Handler) reserveReply(key string) (*replyDone, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	now := h.now()
	for k, d := range h.replied {
		if !d.pending && now.Sub(d.at) >= replyDoneKeep {
			delete(h.replied, k)
		}
	}
	if h.replied == nil {
		h.replied = map[string]*replyDone{}
	}
	if d, ok := h.replied[key]; ok {
		if d.pending {
			return nil, errors.New("this reply is still being posted; ask again")
		}
		return d, nil
	}
	d := &replyDone{pending: true, at: now}
	h.replied[key] = d
	return d, nil
}

// settleReply keeps a posted reply's answer, or forgets a refused one so a resend
// is judged again.
func (h *Handler) settleReply(key string, d *replyDone, post string, err error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.replied[key] != d {
		return
	}
	if err != nil {
		delete(h.replied, key)
		return
	}
	d.post, d.pending, d.at = post, false, h.now()
}

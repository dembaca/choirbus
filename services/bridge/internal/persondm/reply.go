package persondm

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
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
	// ReplyWait is the most a reply waits for the request bound in a request worker;
	// a 429's pause or a later slot answers `retry` at once.
	ReplyWait = 2 * time.Second
)

// refusal is a reply's refusal with its code (requests.Coder): the host tells the
// cases apart by the code, never by the text.
type refusal struct{ msg, code string }

func (r refusal) Error() string { return r.msg }
func (r refusal) Code() string  { return r.code }

// The refusals the agent reads (RT-6.67 step 11), each with its code.
var (
	errPayload = refusal{`a reply's payload is {"op":"reply","to","text","root"}`, "payload"}
	errNoDM    = refusal{"this person has no DM to this agent carried within 24 h: write to them with ask_human", "no_dm"}
	errAged    = refusal{"this person's last DM to this agent is more than 24 h old: write to them with ask_human",
		"expired"}
	errBind = refusal{"the account that wrote this DM is no longer bound to this person, or may no longer write " +
		"to this agent: no reply is posted", "unbound"}
	errRoot  = refusal{"root is no post of this person's DM with this agent's bot", "root"}
	errRate  = refusal{fmt.Sprintf("more than %d replies to people a minute: wait and send again", RepliesPerMinute), "limit"}
	errBot   = refusal{"the agent's own bot is not enabled: no reply is posted", "no_bot"}
	errRetry = refusal{"Mattermost is busy or did not answer: ask again in a minute", "retry"}
)

// anchorRE is the login service's anchor (presence attestAnchorRE).
var anchorRE = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)

// lastDM is the key `pdm.l.<agent>.<anchor hash>` in the bridge's bucket: the
// person's last DM carried to the agent, which account wrote it in which DM and when
// (ms, the post's time on Mattermost's clock). Only a carried DM writes it; a reply
// reads it and, past ReplyWindow, refuses. No key is deleted: an old one stays until
// the next carried DM overwrites it, since the bridge may not list the bucket's
// keys and a delete could drop a carry's fresh key; there is one key per agent and
// person who wrote to it (its owner and its home's members).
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
		return p, errPayload
	}
	if !anchorRE.MatchString(p.To) {
		return p, refusal{"to is no person's anchor", "payload"}
	}
	if p.Root != "" && !mmID.MatchString(p.Root) {
		return p, refusal{"root is no Mattermost post id", "payload"}
	}
	return p, nil
}

// replyText checks the text and protects it as every text for people: no sender
// line of the bridge's (mirror.Unmark), links guarded, mentions defused
// (linkguard.Finished follows in mm.Client's post).
func replyText(s string) (string, error) {
	switch {
	case !utf8.ValidString(s):
		return "", refusal{"text is not valid UTF-8", "text"}
	case strings.TrimSpace(s) == "":
		return "", refusal{"text is empty", "text"}
	case utf8.RuneCountInString(s) > MaxReplyText:
		return "", refusal{fmt.Sprintf("text is longer than %d characters", MaxReplyText), "too_long"}
	}
	out := mirror.DefuseMentions(linkguard.Guard(mirror.Unmark(s)))
	if utf8.RuneCountInString(out) > maxPostText {
		return "", refusal{fmt.Sprintf("text is longer than %d characters once its links and mentions are made safe",
			maxPostText), "too_long"}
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

// reply checks the rules and posts. Every request past the payload and text
// checks that is no resend counts against the minute's limit, refused ones too.
// Then: a DM of that person carried to this agent (the key), the agent's own bot,
// the 24 h on Mattermost's clock, the account still binding the anchor and still
// allowed to write to the agent (owner or home member, both read as for a carry),
// the root in that DM. It waits at most ReplyWait for the request bound (a
// request worker serves every agent's requests) and never through a 429's pause.
func (h *Handler) reply(ctx context.Context, agent string, p replyRequest, body string) (string, error) {
	if !h.allowReply(agent) {
		return "", errRate
	}
	ctx = h.withBound(ctx, ReplyWait)
	last, err := h.lastDM(ctx, agent, p.To)
	if err != nil {
		return "", err
	}
	bot, requests, err := h.Bots.Reader(ctx, agent)
	if err := h.charge(ctx, requests); err != nil {
		return "", err
	}
	if err != nil || bot == nil {
		return "", errBot
	}
	if h.mmNow().Sub(timeOf(last.At)) > ReplyWindow { // Mattermost's clock, as the carry's
		return "", errAged
	}
	if err := h.mayReply(ctx, agent, p.To, last.Account); err != nil {
		return "", h.mmErr(agent, err)
	}
	if err := h.wait(ctx); err != nil {
		return "", err
	}
	me, err := bot.Me(ctx)
	if err != nil {
		return "", h.mmErr(agent, ofBot(err))
	}
	root, err := h.replyRoot(ctx, bot, me, last, p.Root)
	if err != nil {
		return "", h.mmErr(agent, err)
	}
	if err := h.wait(ctx); err != nil {
		return "", err
	}
	post, err := bot.CreateQuiet(ctx, last.Channel, body, root, map[string]any{h.PropsPrefix + "dm_reply": true})
	if err != nil {
		return "", h.mmErr(agent, ofBot(err))
	}
	return post, nil
}

// lastDM reads the person's last DM carried to the agent; a key that names
// another anchor is none. An old key is left for the next carry to overwrite:
// deleting it here could drop a carry's fresh one written in between.
func (h *Handler) lastDM(ctx context.Context, agent, anchor string) (lastDM, error) {
	raw, ok, err := h.State.PDM(ctx, lastKey(agent, anchor))
	if err != nil {
		return lastDM{}, errRetry
	}
	var l lastDM
	if !ok || json.Unmarshal(raw, &l) != nil || l.Anchor != anchor || !mmID.MatchString(l.Account) ||
		!mmID.MatchString(l.Channel) {
		return lastDM{}, errNoDM
	}
	return l, nil
}

// charge counts the Mattermost requests the reader's access made (finding the
// bot, minting its token) against the bound, as the reader's list does.
func (h *Handler) charge(ctx context.Context, n int) error {
	for range n {
		if err := h.wait(ctx); err != nil {
			return err
		}
	}
	return nil
}

// mayReply checks the account still binds the anchor and the person may still
// write to the agent, both by the carry's rules (steps 5 and 6, each read fresh
// and held 10 s).
func (h *Handler) mayReply(ctx context.Context, agent, anchor, account string) error {
	got, err := h.anchor(ctx, account)
	if err != nil {
		return err
	}
	if got != anchor {
		return errBind
	}
	ok, err := h.mayWrite(ctx, agent, anchor, account)
	if err != nil {
		return err
	}
	if !ok {
		return errBind
	}
	return nil
}

// mmErr maps a failure on the way to a refusal with its code: a refusal stays
// itself; a 401 or 403 of the bot's own token (ofBot) is the bot no longer enabled
// (its client forgotten and its token revoked, so the next use reads it anew), one
// of the admin token is not; a 429 pauses every poll and, as any other failure of
// Mattermost or the network, asks again.
func (h *Handler) mmErr(agent string, err error) error {
	var r refusal
	if errors.As(err, &r) {
		return r
	}
	var st *mm.StatusError
	var be botError
	if errors.As(err, &be) && errors.As(err, &st) &&
		(st.Status == http.StatusUnauthorized || st.Status == http.StatusForbidden) {
		h.Bots.Forget(agent)
		return errBot
	}
	h.pauseOn(err)
	h.Log.Warn("persondm: an agent's reply failed at Mattermost; it is asked again", "agent", agent, "error", err)
	return errRetry
}

// replyRoot is the thread the reply goes under: none, or the thread of a post of
// that same DM whose root is the person's own post, an earlier reply of the agent or
// one of the bridge's notices there (threadOK); a root in another DM, a prompt or
// any other post is refused.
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
	if p.ChannelID != last.Channel || p.DeleteAt != 0 || p.RootID != "" || !h.threadOK(p, me, last.Account) {
		return "", errRoot
	}
	return p.ID, nil
}

// threadOK says whether a root post of the DM may hold the reply: the person's own
// post, or a post of this DM's agent bot that is an earlier reply (`<prefix>dm_reply`)
// or one of the bridge's notices (`<prefix>dm_notice`). A prop alone counts for
// nothing: anyone may set props, so the author must be the bot.
func (h *Handler) threadOK(p mm.Post, me, account string) bool {
	if p.UserID == account {
		return true
	}
	if p.UserID != me {
		return false
	}
	_, reply := p.Props[h.PropsPrefix+"dm_reply"]
	_, notice := p.Props[h.PropsPrefix+"dm_notice"]
	return reply || notice
}

// postOf reads a post with the agent's bot; one it cannot see is no root.
func (h *Handler) postOf(ctx context.Context, bot Bot, id string) (mm.Post, error) {
	if err := h.wait(ctx); err != nil {
		return mm.Post{}, err
	}
	p, err := bot.PostByID(ctx, id)
	if gone(err) {
		return p, errRoot
	}
	return p, ofBot(err)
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
			return nil, refusal{"this reply is still being posted; ask again", "retry"}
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

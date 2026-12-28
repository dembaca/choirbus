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
	// ReplyLookback is how far back a reply looks in the DM, on Mattermost's clock,
	// for a post its request id already made: the host resends a request only
	// briefly.
	ReplyLookback = 15 * time.Minute
	// replyDoneKeep is how long a request id's memory is kept (its post, its DM, a
	// lookup that found none).
	replyDoneKeep = ReplyLookback
	// replyDoneMax bounds that memory; past it the oldest settled entry goes.
	replyDoneMax = 4096
	// AttemptsPerMinute bounds an agent's reply attempts in a sliding minute,
	// resends included (the host sends a request up to 8 times in 50 s, so
	// three resent at once reach it); beyond them a reply answers `retry` with no
	// request (errAttempts).
	AttemptsPerMinute = 3 * RepliesPerMinute
	// MaxPostsInFlight bounds the replies' posts running at once over all agents;
	// beyond them a reply answers `retry` and posts nothing.
	MaxPostsInFlight = 16
	// ReplyWait is the most a reply waits for the request bound in a request worker;
	// a 429's pause or a later slot answers `retry` at once.
	ReplyWait = 2 * time.Second
	// ReplyDeadline is the most a request worker spends on a reply: the reads before
	// the post, then the wait for it; below the host's 5 s for a request
	// (requests.REQUEST_SEC), so the host reads the answer, and a post still running
	// answers `retry`.
	ReplyDeadline = 4 * time.Second
	// PostFor bounds the post itself, which runs in a goroutine of its own and is
	// never cut by ReplyDeadline: a post cut short may still be stored, and its
	// resend would post twice. It is mm.Client's own bound on a request.
	PostFor = 20 * time.Second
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
	// errPromptID: a reply does not name an open prompt's id
	errPromptID = refusal{"the text names an open permission prompt's id: write it without that id", "text"}
	// errMMText: Mattermost refused the post (400), whose only content is the text
	errMMText = refusal{"Mattermost refused the text: change it and send again", "text"}
)

// errAttempts is the refusal past AttemptsPerMinute, wait before the next attempt
// is taken. It says nothing of an earlier try, whose post may be stored.
func errAttempts(wait time.Duration) refusal {
	return refusal{fmt.Sprintf("the bridge's limit of %d reply attempts a minute for this agent is reached "+
		"(resends count): ask again in %d s", AttemptsPerMinute, (wait+time.Second-1)/time.Second), "retry"}
}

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

// replyDone is what this process knows of a reply's request id, kept so a resent
// request posts nothing twice: whether a try runs, the post once stored, the DM and
// account of its first try, whether a lookup found none since its post last began,
// and whether a post of it began.
type replyDone struct {
	pending bool
	post    string
	dm      *lastDM
	looked  bool
	begun   bool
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
	if d.post != "" {
		return replyResult(d.post) // the first try's post, whatever this one names
	}
	post, err := h.reply(ctx, agent, req.Request, p, body, key, d)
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

// reply checks the rules and posts. Until the reader has read the presences, the
// attestations and Mattermost's clock after a start it answers `retry`. A request
// id stays with the DM of its first try (the key's account and DM then): a later
// try names that DM, whatever its `to` and text. Unless this process already
// looked and found none, it first looks in that DM for a post of this request id,
// and one found is the answer before any other check. An attempt then counts,
// before any request, against AttemptsPerMinute per agent (beyond them `retry`
// with no request); one refused as not ready counts none. An id whose post began
// gets no final refusal before that lookup ran: only `retry`. Then: the minute's
// limit (a request id counts once, whatever its resends, refused ones too:
// counted at the start, refused only here), the key still naming that DM and
// account, no open prompt's id in the text, the 24 h on Mattermost's clock, the
// account still binding the anchor and still allowed to write to the agent (owner
// or home member, read as for a carry), the root in that DM. It waits at most
// ReplyWait for the request bound (a request worker serves every agent's
// requests) and never through a 429's pause.
func (h *Handler) reply(ctx context.Context, agent, request string, p replyRequest, body, key string,
	d *replyDone) (post string, err error) {
	posting := false
	defer func() {
		if !posting {
			h.settleReply(key, d, post, err) // a post running settles itself
		}
	}()
	if !h.Presence.PresencesRead() || !h.Attest.Read() || !h.clockMeasured() {
		return "", errRetry // not ready: no request to Mattermost, so no attempt counted
	}
	if wait := h.allowAttempt(agent); wait > 0 {
		return "", errAttempts(wait) // no request to Mattermost
	}
	allowed := h.allowReply(agent, request) // counted here, refused only after the lookup
	ctx, cancel := context.WithTimeout(ctx, h.deadline())
	defer cancel()
	ctx = h.withBound(ctx, ReplyWait)
	t, done, err := h.prepare(ctx, agent, request, p.To, d)
	if err != nil || done != "" {
		return done, err // a post of this request id is the answer, before every check
	}
	if err := h.mayPost(ctx, agent, allowed, body, p.To, t); err != nil {
		return "", err
	}
	root, err := h.replyRoot(ctx, t.bot, t.me, t.dm, p.Root)
	if err != nil {
		return "", h.mmErr(agent, t.bot, err)
	}
	posting = true
	return h.postAndWait(ctx, agent, t, root, body, request, key, d)
}

// target is where a reply goes: the request id's DM (dm), the key as it is now
// (cur, curErr), the agent's bot and its id.
type target struct {
	dm, cur lastDM
	curErr  error
	bot     Bot
	me      string
}

// prepare reads the key, the bot and its id, and looks for a post of this request
// id in its DM unless this process looked already and found none. Before that
// lookup ran, an id whose post began is refused only with `retry`.
func (h *Handler) prepare(ctx context.Context, agent, request, anchor string, d *replyDone) (t target, done string,
	err error) {
	defer func() {
		if err != nil && d.begun {
			err = errRetry // a post of it may be stored: no final refusal
		}
	}()
	t.cur, t.curErr = h.lastDM(ctx, agent, anchor)
	if d.dm == nil {
		if t.curErr != nil {
			return t, "", t.curErr
		}
		dm := t.cur
		d.dm = &dm
	}
	t.dm = *d.dm
	if t.bot, err = h.replyBot(ctx, agent); err != nil {
		return t, "", err
	}
	if t.me, err = t.bot.Me(ctx); err != nil { // the reader's client holds its id: no request, no slot
		return t, "", h.mmErr(agent, t.bot, ofBot(err))
	}
	if d.looked {
		return t, "", nil
	}
	if done, err = h.postedBefore(ctx, t.bot, t.me, t.dm, request); err != nil {
		h.pauseOn(err)
		var be botError
		if errors.As(err, &be) && isStatus(err, http.StatusUnauthorized) {
			h.forget(agent, t.bot) // the refused client goes as on any other request
		}
		return t, "", errRetry // the lookup did not answer: never a final refusal
	}
	d.looked = done == ""
	return t, done, nil
}

// mayPost is the checks of a reply that is not posted yet: the minute's limit, the
// key still naming the request id's DM and account, no open prompt's id in the
// text, the 24 h on Mattermost's clock (as the carry's), the binding and the person
// still allowed to write.
func (h *Handler) mayPost(ctx context.Context, agent string, allowed bool, body, anchor string, t target) error {
	if !allowed {
		return errRate
	}
	if t.curErr != nil {
		return t.curErr
	}
	if t.cur.Account != t.dm.Account || t.cur.Channel != t.dm.Channel {
		return errBind // the anchor is bound to another account since the first try
	}
	if h.namesOpenPrompt(agent, body) {
		return errPromptID
	}
	if h.mmNow().Sub(timeOf(t.cur.At)) > ReplyWindow {
		return errAged
	}
	return h.mmErr(agent, t.bot, h.mayReply(ctx, agent, anchor, t.cur.Account))
}

// deadline is the request worker's bound on a reply (ReplyDeadline; the tests shorten it).
func (h *Handler) deadline() time.Duration {
	if h.Deadline > 0 {
		return h.Deadline
	}
	return ReplyDeadline
}

// postAndWait takes a slot of the request bound, then posts in a goroutine of its
// own, bounded by PostFor and never by the request's deadline, and waits for it
// until that deadline: a post still running answers `retry`, and the request id
// stays "being posted" until it settles. At most MaxPostsInFlight posts run at once
// over all agents; WaitPosts waits for them at the bridge's end.
func (h *Handler) postAndWait(ctx context.Context, agent string, t target, root, body, request, key string,
	d *replyDone) (string, error) {
	if err := h.wait(ctx); err != nil {
		h.settleReply(key, d, "", err)
		return "", err
	}
	if ctx.Err() != nil {
		err := refusal{"the reply's time is over; ask again", "retry"}
		h.settleReply(key, d, "", err)
		return "", err // no post after the request's end
	}
	if !h.startPost() {
		err := refusal{"too many replies are being posted; ask again", "retry"}
		h.settleReply(key, d, "", err)
		return "", err
	}
	d.begun, d.looked = true, false // from here the post may be stored
	type result struct {
		id  string
		err error
	}
	done := make(chan result, 1)
	go func() {
		defer h.endPost()
		id, err := h.post(agent, t, root, body, request)
		h.settleReply(key, d, id, err)
		done <- result{id, err}
	}()
	select {
	case r := <-done:
		return r.id, r.err
	case <-ctx.Done():
		return "", refusal{"the reply is still being posted; ask again", "retry"}
	}
}

// post is the reply's post with the agent's bot, with set_online=false and its mark;
// a panic is logged and answers `retry`.
func (h *Handler) post(agent string, t target, root, body, request string) (id string, err error) {
	defer func() {
		if r := recover(); r != nil {
			h.Log.Error("persondm: an agent's reply failed while it was posted", "agent", agent, "panic", fmt.Sprint(r))
			id, err = "", errRetry
		}
	}()
	pctx, cancel := context.WithTimeout(context.Background(), PostFor)
	defer cancel()
	id, err = t.bot.CreateQuiet(pctx, t.dm.Channel, body, root, map[string]any{h.PropsPrefix + "dm_reply": request})
	if isStatus(err, http.StatusBadRequest) {
		return "", errMMText
	}
	return id, h.mmErr(agent, t.bot, ofBot(err))
}

// startPost counts one post in flight, false past MaxPostsInFlight.
func (h *Handler) startPost() bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.inflight >= MaxPostsInFlight {
		return false
	}
	h.inflight++
	h.posts.Add(1)
	return true
}

func (h *Handler) endPost() {
	h.mu.Lock()
	h.inflight--
	h.mu.Unlock()
	h.posts.Done()
}

// WaitPosts waits for the replies' posts still running (each bounded by PostFor);
// Run calls it at its end.
func (h *Handler) WaitPosts() { h.posts.Wait() }

// postedBefore is the post of this request the agent's bot already made in the DM
// (its `<prefix>dm_reply` is the request id, its author the bot): a resend whose
// answer was lost, or one after a restart, posts nothing again. It reads the DM's
// posts of the last ReplyLookback on Mattermost's clock (at most the 1,000 newest
// Mattermost gives). "" when there is none.
func (h *Handler) postedBefore(ctx context.Context, bot Bot, me string, dm lastDM, request string) (string, error) {
	if err := h.wait(ctx); err != nil {
		return "", err
	}
	posts, err := bot.PostsSince(ctx, dm.Channel, h.mmNow().Add(-ReplyLookback).UnixMilli())
	if err != nil {
		return "", ofBot(err)
	}
	for _, p := range posts {
		if v, _ := p.Props[h.PropsPrefix+"dm_reply"].(string); p.UserID == me && v == request {
			return p.ID, nil
		}
	}
	return "", nil
}

// replyBot is the agent's bot through the reader's access: `no_bot` only when the
// agent has none enabled; a failure of Mattermost on the way asks again. During a
// pause it makes no request; each request the access makes (finding the bot,
// minting its token) takes a slot of the bound before it goes (mm.WithThrottle),
// and one whose slot is past the reply's bound or falls in a pause is not sent:
// the reply asks again.
func (h *Handler) replyBot(ctx context.Context, agent string) (Bot, error) {
	if h.paused() {
		return nil, errRetry
	}
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	refused := false // the access calls the throttle on this goroutine
	throttle := func(c context.Context) {
		if !refused && h.wait(c) != nil {
			refused = true
			cancel() // the access's request and those after it fail unsent
		}
	}
	bot, err := h.Bots.Reader(mm.WithThrottle(ctx, throttle), agent)
	if refused {
		return nil, errRetry
	}
	switch {
	case errors.Is(err, ErrNoBot) || (err == nil && bot == nil):
		return nil, errBot
	case err != nil:
		return nil, h.mmErr(agent, nil, err)
	}
	return bot, nil
}

// namesOpenPrompt says whether the text names the id of one of the agent's open
// prompts (as `yes <id>`, `no <id>` or the id alone): a reply does not. The words
// are compared as written and once more with markdown's emphasis marks, zero-width
// characters and soft hyphens taken out.
func (h *Handler) namesOpenPrompt(agent, text string) bool {
	if h.Prompts == nil {
		return false
	}
	notLetter := func(r rune) bool { return r < 'a' || r > 'z' }
	lower := strings.ToLower(text)
	words := append(strings.FieldsFunc(lower, notLetter), strings.FieldsFunc(promptPlain.Replace(lower), notLetter)...)
	open := map[string]bool{}
	for _, id := range h.Prompts.OpenIDs(agent) {
		open[id] = true
	}
	for _, w := range words {
		if open[w] {
			return true
		}
	}
	return false
}

// promptPlain takes out what does not show in a word: markdown's emphasis marks,
// zero-width characters and the soft hyphen.
var promptPlain = strings.NewReplacer("*", "", "_", "", "~", "", "`", "", "\u200b", "", "\u200c", "", "\u200d", "",
	"\u2060", "", "\ufeff", "", "\u00ad", "")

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

// mayReply checks the account still binds the anchor and the person may still
// write to the agent, both by the carry's rules (steps 5 and 6, each read fresh
// and held 10 s).
func (h *Handler) mayReply(ctx context.Context, agent, anchor, account string) error {
	got, err := h.anchor(ctx, account)
	if isStatus(err, http.StatusNotFound) {
		return errBind // the person's account is gone
	}
	if err != nil {
		return err
	}
	if got != anchor {
		return errBind
	}
	ok, err := h.mayWrite(ctx, agent, anchor, account)
	if err != nil {
		return err // a failed membership read asks again
	}
	if !ok {
		return errBind
	}
	return nil
}

// mmErr maps a failure on the way to a refusal with its code: nil stays nil, a
// refusal stays itself; a 401 of the bot's own token (ofBot) is the bot no longer
// enabled, and only the client that failed is dropped and its token revoked; a 403
// of the bot's token is `no_bot` too, its client kept; the admin token's refusals,
// a 429 (which pauses every poll) and any other failure of Mattermost or the
// network ask again.
func (h *Handler) mmErr(agent string, bot Bot, err error) error {
	if err == nil {
		return nil
	}
	var r refusal
	if errors.As(err, &r) {
		return r
	}
	var be botError
	if errors.As(err, &be) && isStatus(err, http.StatusUnauthorized) {
		h.forget(agent, bot)
		return errBot
	}
	if errors.As(err, &be) && isStatus(err, http.StatusForbidden) {
		return errBot
	}
	h.pauseOn(err)
	h.Log.Warn("persondm: an agent's reply failed at Mattermost; it is asked again", "agent", agent, "error", err)
	return errRetry
}

// BotForgetter drops an agent's reader only while bot is the client held
// (readerBots.ForgetIf): a late refusal of an older client leaves a fresh one alone.
type BotForgetter interface {
	ForgetIf(agent string, bot Bot)
}

// forget drops the failed reader: only bot, through BotForgetter where Bots has it.
func (h *Handler) forget(agent string, bot Bot) {
	if f, ok := h.Bots.(BotForgetter); ok && bot != nil {
		f.ForgetIf(agent, bot)
	}
}

// isStatus says whether err is Mattermost's answer status: a StatusError, or the
// refusal mm.Client's posts make of a 400, 404 or 413 (mirror.Refused).
func isStatus(err error, status int) bool {
	var st *mm.StatusError
	var rf *mirror.Refused
	return (errors.As(err, &st) && st.Status == status) || (errors.As(err, &rf) && rf.Status == status)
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

// postOf reads a post with the agent's bot; one it cannot see (404, 403) is no root.
func (h *Handler) postOf(ctx context.Context, bot Bot, id string) (mm.Post, error) {
	if err := h.wait(ctx); err != nil {
		return mm.Post{}, err
	}
	p, err := bot.PostByID(ctx, id)
	if gone(err) || isStatus(err, http.StatusForbidden) { // a root the bot cannot read is refused as root
		return p, errRoot
	}
	return p, ofBot(err)
}

// stamp is one request of an agent's minute.
type stamp struct {
	at      time.Time
	request string
}

// allowReply takes one reply of the agent's minute; a request id already counted
// in it (a resend) counts no second time.
func (h *Handler) allowReply(agent, request string) bool {
	h.mu.Lock()
	defer h.mu.Unlock()
	now := h.now()
	if h.replies == nil || len(h.replies) > 4096 {
		h.replies = map[string][]stamp{}
	}
	var kept []stamp
	seen := false
	for _, st := range h.replies[agent] {
		if now.Sub(st.at) < time.Minute {
			kept = append(kept, st)
			seen = seen || st.request == request
		}
	}
	h.replies[agent] = kept
	if seen {
		return true
	}
	if len(kept) >= RepliesPerMinute {
		return false
	}
	h.replies[agent] = append(kept, stamp{now, request})
	return true
}

// reserveReply starts a try of a request's reply and gives what is known of its
// id: a try still running asks again.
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
	d, ok := h.replied[key]
	if ok && d.pending {
		return nil, refusal{"this reply is still being posted; ask again", "retry"}
	}
	if ok && d.post != "" {
		return d, nil // posted: the answer, the entry stays settled
	}
	if !ok {
		h.dropOldestReply()
		d = &replyDone{}
		h.replied[key] = d
	}
	d.pending, d.at = true, now
	return d, nil
}

// dropOldestReply drops the oldest settled entry once the memory is full. Under h.mu.
func (h *Handler) dropOldestReply() {
	if len(h.replied) < replyDoneMax {
		return
	}
	oldest := ""
	for k, d := range h.replied {
		if !d.pending && (oldest == "" || d.at.Before(h.replied[oldest].at)) {
			oldest = k
		}
	}
	delete(h.replied, oldest)
}

// settleReply ends a try: its post is kept; a refused one keeps what the try
// learned (the DM, the lookup, a post begun) for the next.
func (h *Handler) settleReply(key string, d *replyDone, post string, err error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.replied[key] != d {
		return
	}
	d.pending, d.at = false, h.now()
	if err == nil {
		d.post = post
	}
}

// allowAttempt takes one attempt of the agent's minute (AttemptsPerMinute) and
// gives 0; with none left it takes none and gives the time until the oldest leaves
// the minute.
func (h *Handler) allowAttempt(agent string) time.Duration {
	h.mu.Lock()
	defer h.mu.Unlock()
	now := h.now()
	if h.attempts == nil || len(h.attempts) > 4096 {
		h.attempts = map[string][]time.Time{}
	}
	var kept []time.Time
	for _, at := range h.attempts[agent] {
		if now.Sub(at) < time.Minute {
			kept = append(kept, at)
		}
	}
	if len(kept) >= AttemptsPerMinute {
		h.attempts[agent] = kept
		return kept[0].Add(time.Minute).Sub(now)
	}
	h.attempts[agent] = append(kept, now)
	return 0
}

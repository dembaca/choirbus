// Package permission is the bridge's half of the permission DM (RT-6.13, ADR-014
// phase 5): a session whose home runs over NATS asks the bridge, on
// <req>.permission.<agent>, to DM a Claude Code tool permission prompt to its
// responsible human; the bridge posts it in Mattermost as the agent's own bot
// (the bridge bot when the agent has none, with a first line that names the
// agent) and carries the human's answer, a reply or a reaction in that DM,
// back over NATS on <bus>.hu.dm.<agent>.<anchor token>. Everything fails
// closed: nothing is posted for a request that does not check out, and
// nothing is carried that is not the one person's own answer to that prompt.
//
// Two ops, strict JSON (unknown fields and trailing data refused):
//
//	{"op":"prompt","channel":<home>,"id":<request id>,"to":<anchor>,"name":<username>,"text":<string>}
//	  -> {"v":1,"post":"<Mattermost post id>"}
//	{"op":"note","channel":<home>,"id":<request id>,"text":<string>,"close":<bool>}
//	  -> {"v":1,"posted":true}
//
// A host of 0.132.0 or later adds, only while the bridge's signal names piece 14, `tool`, `salt`,
// `allow` and `call` and `description` to a prompt and `outcome` to a note (offer.go); the bridge then
// writes the DM's line on how to answer itself and the prompt's text for the console (texts.go).
//
// The anchor's single Mattermost account is read from the login service's
// records; its binding must also be proven as inbound does (inbound.ProvenAnchor).
//
// Whose request it is, and whom it may reach (the agent names both, so neither
// is taken on its word): a prompt or a note is refused unless the login
// service's fresh attestation of the agent (presence.attest.<agent>.v1) states
// a home equal to the request's channel and the agent announced a fresh
// membership of that channel (presence.Snapshot.MemberFresh); both failures
// say the same "not the agent's home". A prompt's target anchor must be the
// attested owner or one of the attested trusted humans.
//
// The limits: at most PerAgent (16) open prompts per agent, PerOwner (32)
// across the agents attested to one owner and Total (256), each refused with no
// eviction of an older prompt; at most PerMinute (6) prompts a minute per agent
// and per (agent, target anchor).
package permission

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/directdm"
	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
	"github.com/nats-io/nats.go"
)

// The bounds: text in runes, open prompts, and how long one stays open.
const (
	MaxPromptText = 16000
	MaxNoteText   = 2000
	PerAgent      = 16
	PerOwner      = 32
	Total         = 256
	// PerMinute is how many prompts one agent, and one agent to one person, may
	// open in a sliding minute.
	PerMinute = 6
	Lifetime  = 24 * time.Hour
	// the poll: every FastEvery during a prompt's first FastFor, then SlowEvery
	FastEvery = 2 * time.Second
	FastFor   = 10 * time.Minute
	SlowEvery = 30 * time.Second
	anchorTTL = 60 * time.Second
	// clockSlack is how far before the bridge's clock the poll starts when the
	// prompt's own time could not be read.
	clockSlack = time.Minute
	logEvery   = time.Minute
	rateWindow = time.Minute
)

// idRE is a Claude Code permission request id: five letters a-z without l.
var idRE = regexp.MustCompile(`^[a-km-z]{5}$`)

// anchorRE is the login service's anchor.
var anchorRE = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)

// Poster is what the handler does in Mattermost as one bot (mm.Client).
type Poster interface {
	DirectChannel(ctx context.Context, otherUserID string) (string, error)
	Create(ctx context.Context, channelID, text, rootID string, props map[string]any) (string, error)
	PostByID(ctx context.Context, postID string) (mm.Post, error)
	PostsSince(ctx context.Context, channelID string, since int64) ([]mm.Post, error)
}

// Bots gives an agent's own bot, joined to home, or nil while it has none.
type Bots interface {
	Bot(ctx context.Context, agent, home string) Poster
}

// Accounts is inbound.Accounts: the records of the login service.
type Accounts interface {
	Owner(anchor string) string
	Record(userID string) (inbound.Account, bool)
	Anchor(userID string) string
	Bound(userID, authService, authData string) string
}

// Users reads an account with the admin token (how it logs in).
type Users interface {
	GetUser(ctx context.Context, userID string) (mm.User, error)
}

// Presence is the memberships the agents announced (presence.Snapshot).
type Presence interface {
	MemberFresh(channel, name string) bool
}

// Attest is the login service's attestations of the agents
// (presence.Attestations): false when there is no fresh one.
type Attest interface {
	Get(agent string) (presence.Attestation, bool)
}

// Publisher publishes and returns once the server took the message
// (inbound.Confirmed).
type Publisher interface {
	Publish(subject string, data []byte) error
	PublishMsg(m *nats.Msg) error // with headers (inbound.DMHeader)
}

// Judged is the person-DM reader's note of a judged post (store.Seen.MarkDMPost).
type Judged interface {
	MarkDMPost(ctx context.Context, post, value string) error
}

// Handler answers the permission requests and carries the answers.
type Handler struct {
	Log       *slog.Logger
	Homes     *homes.Set
	Accounts  Accounts
	Users     Users // nil: no proof can be checked, so nobody binds
	Bots      Bots  // nil: the bridge bot posts
	Bridge    Poster
	Presence  Presence // nil: every request is refused
	Attest    Attest   // nil: every request is refused
	Publisher Publisher
	BusPrefix string // "bus"
	// Console is the console's origin (CB_BRIDGE_CONSOLE_URL); "": a DM links to no prompt there.
	Console string
	// PromptsPrefix is the prompt records' subject prefix (CB_BRIDGE_PROMPTS_PREFIX); "": none are written.
	PromptsPrefix string
	Now           func() time.Time // time.Now when nil
	Tick          time.Duration    // how often Run looks for due polls; 1 s when zero
	// Edited sends the line on a yes from an edited post, shared with the person-DM
	// reader (RT-6.13 step 7); nil: one of the handler's own, in memory only.
	Edited *Teller
	// Judged notes a post the poll carried as judged for the person-DM reader
	// (store.Seen's `pdm.<post>` `n`), so a later edit of it gets no line, also
	// after a restart (RT-6.67 step 7); nil: in memory only (Carried).
	Judged Judged

	mu      sync.Mutex
	open    map[key]*prompt
	anchors map[string]cachedAnchor
	logged  map[string]time.Time
	rates   map[string][]time.Time
	recs    map[string]*agentRecord
	closing map[key]*closing // closed prompts whose text messages are to be overwritten
	// closed is the prompts closed within ClosedClaims, whose answers written before
	// the close Claims still takes (RT-6.67 step 7)
	closed map[key]closedPrompt
	own    *Teller // Edited's stand-in while it is nil
}

// teller is Edited, else the handler's own Teller.
func (h *Handler) teller() *Teller {
	if h.Edited != nil {
		return h.Edited
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.own == nil {
		h.own = &Teller{Log: h.Log}
	}
	return h.own
}

type key struct{ agent, id string }

type cachedAnchor struct {
	anchor string
	at     time.Time
}

type prompt struct {
	home, post, dm, account, anchor, name string
	owner                                 string // the owner's anchor by the agent's attestation
	poster                                Poster
	createAt                              int64 // ms, the prompt post's
	readTo                                int64 // ms, Mattermost's: the newest post the poll judged in the DM
	opened, next                          time.Time
	pending                               bool // reserved, not posted yet
	seenPosts, seenReactions              map[string]bool
	carrying                              map[string]bool // posts carryOne is carrying now (Carried)
	warnedAnchor                          bool
	text                                  string // the DM text cut for the record (RT-6.43)
	cut                                   bool
	answered                              bool // an answer was carried
	// offer is what the host's new keys say (nil: a request without them); the text messages
	// follow it while the prompt is open (texts.go).
	offer        *offer
	last         string // "refused" after a refused signature
	textsDirty   bool
	textsAt      time.Time  // when the text messages were last published
	refusedNoted bool       // the line under the prompt for a refused signature is posted
	early        *earlyNote // a closing note that came while the DM was being sent
	doubt        bool       // the host says it may be answered at the terminal already (doubt.go)
	doubtDirty   bool
	doubtAt      time.Time // when the doubt message was last published
}

type payload struct {
	Op      string  `json:"op"`
	Channel string  `json:"channel"`
	ID      string  `json:"id"`
	To      *string `json:"to"`
	Name    *string `json:"name"`
	Text    string  `json:"text"`
	Close   *bool   `json:"close"`
}

func (h *Handler) now() time.Time {
	if h.Now != nil {
		return h.Now()
	}
	return time.Now()
}

// warn logs at most one line per key a minute.
func (h *Handler) warn(k, msg string, args ...any) {
	h.mu.Lock()
	now := h.now()
	if last, ok := h.logged[k]; ok && now.Sub(last) < logEvery {
		h.mu.Unlock()
		return
	}
	if h.logged == nil || len(h.logged) > 1024 {
		h.logged = map[string]time.Time{}
	}
	h.logged[k] = now
	h.mu.Unlock()
	h.Log.Warn(msg, args...)
}

// Piece answers one permission request of agent (the subject's last token).
func (h *Handler) Piece(ctx context.Context, agent string, req requests.Request) ([]requests.Reply, error) {
	r, err := readRequest(req.Payload)
	if err != nil {
		return nil, err
	}
	p := r.payload
	if !h.Homes.Has(p.Channel) {
		return nil, fmt.Errorf("the bridge serves no home %q", p.Channel)
	}
	if !idRE.MatchString(p.ID) {
		return nil, errors.New("id is no permission request id (five letters a-z without l)")
	}
	if p.Op != "prompt" && p.Op != "note" && p.Op != "doubt" {
		return nil, fmt.Errorf("op %q is not prompt, note or doubt", p.Op)
	}
	att, err := h.attested(agent, p.Channel)
	if err != nil {
		return nil, err
	}
	if p.Op == "prompt" {
		if r.hasClose {
			return nil, errors.New("a prompt has no close")
		}
		return h.prompt(ctx, agent, r, att, func() error { return req.Late(h.now()) })
	}
	if p.Op == "doubt" {
		return h.doubt(agent, r)
	}
	if p.To != nil || p.Name != nil {
		return nil, errors.New("a note has no to or name")
	}
	return h.note(ctx, agent, r)
}

// attested is the agent's fresh attestation, once it states channel as the
// agent's home and the agent announced a fresh membership there. Whichever of
// the two fails, the error is the same: it tells nothing about other agents.
func (h *Handler) attested(agent, channel string) (presence.Attestation, error) {
	if h.Attest == nil {
		return presence.Attestation{}, errors.New("no fresh attestation of the agent")
	}
	att, ok := h.Attest.Get(agent)
	if !ok {
		return presence.Attestation{}, errors.New("no fresh attestation of the agent")
	}
	if !att.HasHome || att.Home != channel || h.Presence == nil || !h.Presence.MemberFresh(channel, agent) {
		return presence.Attestation{}, errors.New("not the agent's home")
	}
	return att, nil
}

// text checks and defuses one text.
func text(s string, max int) (string, error) {
	if !utf8.ValidString(s) {
		return "", errors.New("text is not valid UTF-8")
	}
	if strings.TrimSpace(s) == "" {
		return "", errors.New("text is empty")
	}
	s = linkguard.Guard(s) // RT-6.15 step 4 (#627): what is posted is what is bounded
	if utf8.RuneCountInString(s) > max {
		return "", fmt.Errorf("text is longer than %d characters", max)
	}
	return mirror.DefuseMentions(s), nil
}

func result(v any) ([]requests.Reply, error) {
	out, err := json.Marshal(v)
	if err != nil {
		return nil, err
	}
	return []requests.Reply{{Result: out}}, nil
}

// prompt posts the prompt's DM. late says whether the host stopped waiting (requests.Request.Late): asked
// before the direct channel is opened and before the post is made, it posts nothing then and forgets the
// prompt (RT-6.13 step 7).
func (h *Handler) prompt(ctx context.Context, agent string, r request, att presence.Attestation,
	late func() error) ([]requests.Reply, error) {
	p, o := r.payload, r.offer
	body, err := text(p.Text, MaxPromptText)
	if err != nil {
		return nil, err
	}
	dmText := body // link-guarded and mention-defused: what the DM says, and all the record keeps
	if p.To == nil || !anchorRE.MatchString(*p.To) {
		return nil, errors.New("to is no anchor")
	}
	to := *p.To
	if !att.Names(to) {
		return nil, errors.New("not the agent's owner or one of its trusted humans")
	}
	if p.Name == nil || *p.Name == "" {
		return nil, errors.New("name is empty")
	}
	account := h.Accounts.Owner(to)
	if account == "" {
		return nil, errors.New("no single Mattermost account is bound to that person")
	}
	rec, ok := h.Accounts.Record(account)
	if !ok || !strings.EqualFold(rec.Name, *p.Name) {
		return nil, errors.New("the account's name is not the one given")
	}
	got, err := h.anchorOf(ctx, p.Channel, account, false)
	if err != nil {
		return nil, fmt.Errorf("the account was not read: %w", err)
	}
	if got != to {
		return nil, errors.New("the person's binding is not proven")
	}
	k := key{agent, p.ID}
	pr, err := h.reserve(k, p.Channel, to, att.Owner)
	if err != nil {
		return nil, err
	}
	poster, own := h.poster(ctx, agent, p.Channel)
	if poster == nil {
		h.forget(k, pr)
		return nil, errors.New("the bridge has no bot to post with")
	}
	if !own {
		body = "From agent `" + agent + "`:\n\n" + body
	}
	body += h.answerLine(agent, r, to == att.Owner)
	post, createAt, dm, written, err := h.send(ctx, poster, account, body, late)
	if err != nil {
		h.forget(k, pr)
		// ids only: neither the prompt's text nor the person (RT-6.13 step 7)
		h.warn("relay "+agent, "permission: a prompt was not relayed", "agent", agent, "prompt", p.ID, "error", err)
		return nil, err
	}
	h.mu.Lock()
	pr.home, pr.post, pr.dm, pr.account, pr.anchor, pr.name = p.Channel, post, dm, account, to, rec.Name
	pr.poster, pr.createAt, pr.pending = poster, createAt, false
	h.shownLocked(agent, pr, to, dmText)
	pr.next = h.now()
	early := takeOfferLocked(pr, o)
	h.mu.Unlock()
	h.closeEarly(ctx, k, pr, early)
	return promptResult(post, written)
}

// promptResult is the answer that names the prompt's post, with the post's
// Mattermost time in the header Cb-Prompt-Written, which a host compares with an
// answer's Cb-Written (RT-6.13 step 7); none when it was not read (0).
func promptResult(post string, written int64) ([]requests.Reply, error) {
	out, err := result(struct {
		V    int    `json:"v"`
		Post string `json:"post"`
	}{1, post})
	if err != nil {
		return nil, err
	}
	out[0].Header = inbound.Header(map[string]int64{inbound.HeaderPromptWritten: written})
	return out, nil
}

// poster is the agent's own bot, or the bridge bot (own false).
func (h *Handler) poster(ctx context.Context, agent, home string) (poster Poster, own bool) {
	if h.Bots != nil {
		if b := h.Bots.Bot(ctx, agent, home); b != nil {
			return b, true
		}
	}
	if h.Bridge == nil {
		return nil, false
	}
	return h.Bridge, false
}

// send posts the prompt in the person's DM: its post, the bound the poll reads
// from, the DM, and the post's create_at as Mattermost wrote it (0 when it was
// not read).
func (h *Handler) send(ctx context.Context, poster Poster, account, body string,
	late func() error) (post string, createAt int64, dm string, written int64, err error) {
	if err := late(); err != nil { // the host stopped waiting: nothing is posted (RT-6.13 step 7)
		return "", 0, "", 0, err
	}
	// one open at a time per bot and person, and one retry after a 403: two prompts
	// to a person without a DM do not race over its creation (RT-6.13 step 7, #1740)
	dm, err = directdm.Open(ctx, poster, account)
	if err != nil {
		return "", 0, "", 0, fmt.Errorf("the direct channel: %w", err)
	}
	post, err = directdm.PostOpened(ctx, func() (string, error) {
		if err := late(); err != nil { // asked again before each post, the retry's too
			return "", err
		}
		return poster.Create(ctx, dm, body, "", nil)
	})
	if errors.Is(err, requests.ErrLate) {
		return "", 0, "", 0, err
	}
	if err != nil {
		return "", 0, "", 0, fmt.Errorf("the post: %w", err)
	}
	p, err := poster.PostByID(ctx, post)
	if err != nil || p.CreateAt <= 0 {
		// The DM is out: an error now would leave it with nobody carrying its answer.
		// The bridge's clock less a minute bounds the poll instead; an answer still has
		// to name this prompt (its id, or its thread), so an earlier bound carries no
		// other post.
		h.warn("time "+post, "permission: the prompt's time was not read; polling from the bridge's clock",
			"error", err)
		return post, h.now().Add(-clockSlack).UnixMilli(), dm, 0, nil
	}
	return post, p.CreateAt, dm, p.CreateAt, nil
}

// reserve takes the (agent, id) slot before anything is posted, within the
// limits: open prompts of the agent, of its owner and in all, then the rates
// of the agent and of the agent to this person. Nothing is evicted.
func (h *Handler) reserve(k key, home, to, owner string) (*prompt, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.open == nil {
		h.open = map[key]*prompt{}
	}
	h.expireLocked()
	if _, dup := h.open[k]; dup {
		return nil, errors.New("already open")
	}
	perAgent, perOwner := 0, 0
	for ok, o := range h.open {
		if ok.agent == k.agent {
			perAgent++
		}
		if o.owner == owner {
			perOwner++
		}
	}
	switch {
	case perAgent >= PerAgent:
		return nil, errors.New("too many open prompts of this agent")
	case perOwner >= PerOwner:
		return nil, errors.New("too many open prompts of this agent's owner")
	case len(h.open) >= Total:
		return nil, errors.New("too many open prompts")
	}
	now := h.now()
	ka, kt := "a\x00"+k.agent, "t\x00"+k.agent+"\x00"+to
	ra, rt := h.recent(ka, now), h.recent(kt, now)
	if len(ra) >= PerMinute || len(rt) >= PerMinute {
		return nil, errors.New("too many prompts; try again in a minute")
	}
	if len(h.rates) > 1024 {
		h.rates = map[string][]time.Time{}
	}
	h.rates[ka], h.rates[kt] = append(ra, now), append(rt, now)
	pr := &prompt{home: home, owner: owner, pending: true, opened: now,
		seenPosts: map[string]bool{}, seenReactions: map[string]bool{}}
	h.open[k] = pr
	return pr, nil
}

// recent is the times under key within the last rateWindow; h.mu is held.
func (h *Handler) recent(key string, now time.Time) []time.Time {
	if h.rates == nil {
		h.rates = map[string][]time.Time{}
	}
	var out []time.Time
	for _, t := range h.rates[key] {
		if now.Sub(t) < rateWindow {
			out = append(out, t)
		}
	}
	return out
}

func (h *Handler) forget(k key, pr *prompt) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.open[k] == pr {
		delete(h.open, k)
	}
}

// expireLocked forgets what opened more than Lifetime ago.
func (h *Handler) expireLocked() {
	now := h.now()
	for k, p := range h.open {
		if now.Sub(p.opened) >= Lifetime {
			delete(h.open, k)
			h.closedLocked(k, p)
			h.archiveLocked(k, p, stateOnLeaving(p, "expired"), "lapsed")
		}
	}
}

func (h *Handler) note(ctx context.Context, agent string, r request) ([]requests.Reply, error) {
	p, outcome := r.payload, r.outcome
	body, err := text(p.Text, MaxNoteText)
	if err != nil {
		return nil, err
	}
	k := key{agent, p.ID}
	h.mu.Lock()
	h.expireLocked()
	pr := h.open[k]
	closes := p.Close != nil && *p.Close
	if !takesNote(pr, p.Channel, closes) {
		h.mu.Unlock()
		return nil, errors.New("no open prompt")
	}
	if pr.pending { // the DM is still being sent: the prompt closes, and the note follows it, once it is out
		pr.early = &earlyNote{text: body, outcome: outcome}
		h.mu.Unlock()
		return posted(false)
	}
	poster, dm, root := pr.poster, pr.dm, pr.post
	again := h.refusedLocked(pr, outcome)
	h.mu.Unlock()
	if again {
		// one line for refused signatures: a later one only renews the text messages
		return posted(false)
	}
	if closes {
		h.finish(k, pr, outcome) // the text is overwritten at once, however long Mattermost takes
	}
	if _, err := poster.Create(ctx, dm, body, root, nil); err != nil {
		h.unnoteRefused(pr, outcome)
		return nil, fmt.Errorf("the note: %w", err)
	}
	return posted(true)
}

// takesNote says whether a prompt is open in channel for a note: a pending one, whose DM is still
// being sent, only for a closing one.
func takesNote(pr *prompt, channel string, closes bool) bool {
	if pr == nil || pr.home != channel {
		return false
	}
	return !pr.pending || closes
}

func posted(yes bool) ([]requests.Reply, error) {
	return result(struct {
		V      int  `json:"v"`
		Posted bool `json:"posted"`
	}{1, yes})
}

// takeOfferLocked keeps the request's offer on a prompt whose DM is out, so its text messages follow,
// unless a closing note came meanwhile, which it returns; h.mu is held.
func takeOfferLocked(pr *prompt, o *offer) *earlyNote {
	if pr.early == nil {
		pr.offer, pr.textsDirty = o, o != nil
	}
	return pr.early
}

// earlyNote is a closing note that came while its prompt's DM was still being sent.
type earlyNote struct{ text, outcome string }

// closeEarly closes a prompt whose closing note came while its DM was being sent: its text was never
// handed on, so nothing is written to the console, and the note goes under the DM now.
func (h *Handler) closeEarly(ctx context.Context, k key, pr *prompt, early *earlyNote) {
	if early == nil {
		return
	}
	h.finish(k, pr, early.outcome)
	if _, err := pr.poster.Create(ctx, pr.dm, early.text, pr.post, nil); err != nil {
		h.warn("note "+k.agent, "permission: the closing note was not posted", "agent", k.agent, "error", err)
	}
}

// unnoteRefused lets the next refused signature post its line, when this one's failed.
func (h *Handler) unnoteRefused(pr *prompt, outcome string) {
	if outcome != "refused" {
		return
	}
	h.mu.Lock()
	pr.refusedNoted = false
	h.mu.Unlock()
}

// AnchorOf is anchorOf for the person-DM reader (RT-6.67 step 6), the one
// proof of an account for both paths: "" with no error when the account binds
// nobody, or when the bridge has no admin token to check the proof with.
func (h *Handler) AnchorOf(ctx context.Context, account string, cached bool) (string, error) {
	return h.anchorOf(ctx, "@dm", account, cached)
}

// anchorOf is the anchor the account binds in home now, "" when none: with
// only as the proof holds (inbound.anchorOf's rule, inbound.ProvenAnchor; no
// admin client: nothing).
// A cached answer is at most anchorTTL old.
func (h *Handler) anchorOf(ctx context.Context, home, account string, cached bool) (string, error) {
	ck := account + "@" + home
	if cached {
		h.mu.Lock()
		c, ok := h.anchors[ck]
		h.mu.Unlock()
		if ok && h.now().Sub(c.at) < anchorTTL {
			return c.anchor, nil
		}
	}
	anchor := ""
	if h.Users == nil {
		return "", nil
	}
	u, err := h.Users.GetUser(ctx, account)
	if err != nil {
		return "", err
	}
	anchor = inbound.ProvenAnchor(h.Accounts, account, u)
	h.mu.Lock()
	if h.anchors == nil || len(h.anchors) > 1024 {
		h.anchors = map[string]cachedAnchor{}
	}
	h.anchors[ck] = cachedAnchor{anchor, h.now()}
	h.mu.Unlock()
	return anchor, nil
}

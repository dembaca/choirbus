// Package mirror turns NATS bus messages of a home into Mattermost posts with
// the bridge's own bot, or each agent's own bot where that is on (RT-6.44),
// one way (RT-6.36, ADR-016 point 4): the NATS side stays the source of
// truth, the mirror is for people.
//
// Every mirrored post carries the NATS id in its props, so an agent's MCP
// server drops it on read instead of reading it twice. A message already in
// the id map is skipped, so a restart after a crash neither repeats nor loses
// a post (best effort: a crash between the Mattermost post and the map write
// can repeat that one post, never drop one).
package mirror

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

// MaxProps bounds the props a sender may carry through: the bus's own cap
// (a2a.user_props) is 2 000 characters of key and value.
const MaxProps = 2000

// MaxPost bounds a mirrored post's text: Mattermost refuses one above 16 383
// characters, so the mirror cuts to 16 000 runes and marks the cut. A bus post
// above that is one the agents read over NATS in full; the mirror is for
// people and says it was cut.
const MaxPost = 16000

// Post is what the bridge remembers about a mirrored message.
type Post struct {
	ID     string `json:"id"`             // the Mattermost post id
	RootID string `json:"root,omitempty"` // the Mattermost root, when it answers one
	// Reaction marks the entry of a reaction or an unreaction: it holds the
	// reacted post's id so the map still answers for the reaction's sequence,
	// but it is no way back, which stays the post's own (the Store's Save).
	Reaction bool `json:"reaction,omitempty"`
	// Answers are an ask's own alternatives as the asking agent sent them
	// (ask_answers), kept so a console answer's note can name the chosen one's
	// text (#654, ChoiceText); none for any other post or an older entry.
	Answers []string `json:"answers,omitempty"`
	// Asker is the agent that sent the post when it is an ask (#1265): a note about an ask
	// (the ask hint) is posted only under an ask its own agent sent. None for any other post
	// or an entry from before this field.
	Asker string `json:"asker,omitempty"`
	// Sender and At say whose post the copy is and when the stream took it (ADR-046, RT-6.42
	// step 11): the NATS sender's name and the stream's timestamp of the original in
	// nanoseconds since the epoch, the number a host's delivery names for the same message.
	// The history answer hands both to a host as the proof of the copy. None for a reaction,
	// a person's post and an entry from before these fields: such an entry proves no copy.
	Sender string `json:"sender,omitempty"`
	At     int64  `json:"at,omitempty"`
}

// stamp is the stream's timestamp of a message as the id map keeps it (Post.At): its
// nanoseconds since the epoch, 0 for a message whose time is not known.
func stamp(at time.Time) int64 {
	if at.IsZero() {
		return 0
	}
	return at.UnixNano()
}

// Refused is Mattermost refusing a message for good (4xx, but not 429: a rate
// limit is transient). The reader logs it and moves on: one unmirrorable post
// must not stop a home.
type Refused struct {
	Status int
	Err    error
}

func (r *Refused) Error() string {
	return fmt.Sprintf("mattermost refused it (%d): %v", r.Status, r.Err)
}
func (r *Refused) Unwrap() error { return r.Err }

// Sink writes to Mattermost with the bridge's bot.
type Sink interface {
	// Create posts `text` in channelID, as a reply to rootID when that is set,
	// with props; it returns the new post's id.
	Create(ctx context.Context, channelID, text, rootID string, props map[string]any) (string, error)
	// React adds emoji to a post, Unreact removes the bridge's own reaction.
	React(ctx context.Context, postID, emoji string) error
	Unreact(ctx context.Context, postID, emoji string) error
}

// Store is the id map, the position and the reaction counts, in the bridge's
// own KV bucket.
type Store interface {
	Position(ctx context.Context, home string) (uint64, bool, error)
	Post(ctx context.Context, home string, seq uint64) (Post, bool, error)
	// Seq is the way back: the stream sequence of the message a Mattermost post of
	// this home mirrors or carries (target.go: a bot's post that is the bridge's own copy).
	Seq(ctx context.Context, home, post string) (uint64, bool, error)
	// Save remembers a mirror and moves the home's position. A message that
	// became a post also gets the way back from the post to its sequence; a
	// Post with Reaction set gets none, so a reaction never replaces the way
	// back of the post it reacted to.
	Save(ctx context.Context, home string, seq uint64, p Post) error
	// Reaction adds or removes one sender's reaction of a home's message and
	// emoji, and returns how many senders reacted; the bridge's bot reacts on
	// 1 and unreacts on 0.
	// The message is named by ref: its stream sequence in decimal (SeqRef),
	// or a Mattermost post named by its id (MMRef, replies).
	Reaction(ctx context.Context, home, ref, emoji, sender string, add bool) (int, error)
	// OwnReaction says whether the sender's own bot holds its reaction
	// (RT-6.44); SetOwnReaction records or clears that, beside the counts.
	OwnReaction(ctx context.Context, home, ref, emoji, sender string) (bool, error)
	SetOwnReaction(ctx context.Context, home, ref, emoji, sender string, on bool) error
}

// Links resolves an agent's name to the Mattermost username of its bot, when
// the link is proven, like RT-6.37 step 4. Unknown or unproven: "".
type Links interface {
	ShownAs(ctx context.Context, agent string) (string, error)
}

// LinksNone resolves nothing: the attribution names the NATS name (the phase
// before the presence consumer is wired in).
type LinksNone struct{}

// ShownAs implements Links.
func (LinksNone) ShownAs(context.Context, string) (string, error) { return "", nil }

// Bots gives an agent its own Mattermost bot to post and react with
// (RT-6.44, internal/agentbots); nil means the one bridge bot.
type Bots interface {
	Bot(ctx context.Context, name, home string) Sink
	// Unreact removes name's own bot's reaction from a post whatever state
	// the bot is in, nil when it is gone already; an error is retried.
	Unreact(ctx context.Context, name, post, emoji string) error
	// Forget drops a bot's client after Mattermost failed it, so the next
	// use finds the bot and mints its token again.
	Forget(name string)
}

// PostLinks turns the post ids of an agent's text, a post of the channel
// channelID, into readable permalinks (internal/postlinks, #476, RT-6.15
// step 7); what it cannot link stays as it was, and it never fails a post.
// A session links the texts of one post, its text and its ask's card (#723),
// under one bound; done ends it. request is the id of the held post an ask names
// (askRequest), "" for none: card also shows it, where it stands as code, as a
// link called "the request" (RT-6.63 step 6), text never does.
type PostLinks interface {
	Session(ctx context.Context, channelID, request string) (text, card func(string) string, done func())
}

// Mirror mirrors messages of one home.
type Mirror struct {
	Home   string // the home's channel name, for the NATS subject and the id
	Prefix string // the props prefix, the same as the home's MM_PROPS_PREFIX
	Log    *slog.Logger
	Sink   Sink
	Store  Store
	Links  Links
	Bots   Bots // optional: the agents' own bots; nil posts everything with Sink
	// Asks (RT-6.11, ask.go) need the lookup of a person's username; without
	// it they are mirrored like any post. Replies and reactions (target.go) reads the posts a message names by Mattermost id
	// with Targets; without it nothing such is written.
	Targets   Targets
	People    People
	Directory Directory
	// Files (files.go): the copies of the posts, for the sender's
	// copy request; nil records none.
	Copies *Copies
	// PostLinks links the post ids in a mirrored text; nil leaves them text.
	PostLinks PostLinks
	// Reports (report.go) tells the agent of a final refusal; nil tells nobody.
	Reports *Reports
	// A person's answers from the console (answer.go, RT-6.42 step 14): the
	// account records, the usernames and the last answers; without all three
	// no note is posted, logged. Notes finds a note posted before a crash;
	// nil posts it again.
	Owners      Owners
	Usernames   Usernames
	Answers     Answers
	Notes       NoteCheck
	people      personCache
	mentions    mentionLimit
	answerDrops answerDropLog
	remarkDrops remarkDropLog
	remarkLimit noteLimit // by the stream's time, apart from the answers' notes
	// Console is CB_BRIDGE_CONSOLE_URL as its origin, "" for none: the link to the console of
	// an ask that needs one (#1312). noConsoleSaid keeps the log of its absence to one line.
	Console       string
	noConsoleSaid bool
	noteLimit     noteLimit
	folds         map[string]Fold // fold.<home>, read once (loadFolds)
	foldsRead     bool
	lookup        lookupState
	asked         answerCards      // a person's last post per thread (answercard.go, RT-6.36 step 10)
	clock         func() time.Time // tests: the lookup bound's and the note limit's clock
}

// Handle mirrors one message; sender is the subject's last token, seq the
// stream sequence. It is idempotent: a message already saved is skipped.
func (m *Mirror) Handle(ctx context.Context, channelID func(context.Context) (string, error),
	sender string, seq uint64, msg message.Msg) error {
	if seen, done, err := m.Store.Post(ctx, m.Home, seq); err != nil {
		return err
	} else if done {
		// Already mirrored (a replay after a crash): only move the position on.
		return m.save(ctx, seq, seen)
	}
	cid, err := channelID(ctx)
	if err != nil {
		return err
	}
	shown, err := m.Links.ShownAs(ctx, sender)
	if err != nil {
		// Display only: a roster or presence hiccup must not stop a post.
		m.Log.Info("bridge: shown_as not resolved", "agent", sender, "error", err)
		shown = ""
	}
	linked := shown
	if shown == "" {
		shown = sender
	}
	// Replies (target.go): a Mattermost post named by its id is checked
	// before anything is looked up or written; one that fails is skipped.
	mmTarget, skipped, err := m.replyTarget(ctx, cid, sender, linked, seq, msg)
	if err != nil || skipped {
		return err
	}
	id := fmt.Sprintf("n1:%s:%d", m.Home, seq)
	link, cardLink, done := m.linker(ctx, cid, msg)
	defer done()
	text := m.linkIDs(link, msg.Text)
	keep, cards, asks := "", []any(nil), msg.Kind == message.Post
	in := msg.Props
	if asks {
		// The ask's card and its one mention; its own keys never pass.
		if keep, cards, err = m.ask(ctx, sender, id, msg, cardLink); err != nil {
			return err
		}
		m.logOutsider(ctx, cid, sender, keep)
		in = m.withoutAsk(msg.Props)
		text = m.askText(ctx, sender, seq, msg, text, cards)
	}
	cards = m.withDebugCard(cards, id, msg)
	props := m.senderProps(in)
	props[m.Prefix+"nats_id"] = id
	props[m.Prefix+"shown_as"] = shown
	p := Post{}
	switch msg.Kind {
	case message.Post:
		root := ""
		if msg.MMRoot != "" {
			root = mmTarget.ThreadRoot()
		} else if msg.Root != nil {
			if r, ok, err := m.Store.Post(ctx, m.Home, *msg.Root); err != nil {
				return err
			} else if ok && r.ID != "" {
				// The entry may itself be a Mattermost reply (a person's, or a
				// mirrored agent reply): Mattermost refuses a reply as a root, so
				// the copy joins that reply's thread.
				root = r.ID
				if r.RootID != "" {
					root = r.RootID
				}
			} else {
				props[m.Prefix+"nats_root"] = fmt.Sprintf("n1:%s:%d", m.Home, *msg.Root)
			}
		}
		undo := m.answerForm(answerIn{sender, root, msg, &text, &cards, props}) // RT-6.36 step 10
		if cards != nil {
			props["attachments"] = cards
		}
		// Files (files.go): the files go only with the sender's own
		// bot, which uploaded them; the bridge bot never posts one.
		attached, refusedFiles := []string{}, []RefusedFile(nil)
		create := func(root string) (string, error) {
			if own := m.own(ctx, sender); own != nil {
				// The agent's own bot shows who wrote it: no attribution line.
				text := posted(unmark(text), keep)
				if len(msg.Files) > 0 {
					pid, in, out, err := m.copyFiles(ctx, own, sender, cid, text, root, props, msg.Files)
					if err == nil {
						attached, refusedFiles = in, out
					}
					return pid, err
				}
				pid, err := own.Create(ctx, cid, text, root, props)
				m.failed(sender, err)
				return pid, err
			}
			refusedFiles = refuseAll(msg.Files, WhyNoBot)
			return m.Sink.Create(ctx, cid, attribution(shown, text, keep)+notAttached(refusedFiles), root, props)
		}
		create = undo.orPlain(create)
		pid, err := create(root)
		var refused *Refused
		if err != nil && root != "" && msg.Root != nil && errors.As(err, &refused) &&
			strings.Contains(strings.ToLower(refused.Error()), "root") {
			// RT-6.36 step 4: safety net for a root whose copy was really deleted:
			// Mattermost's refusal names root_id, and the reply goes top-level
			// naming the NATS root, as the MCP server's own reply does, so nobody
			// who reads Mattermost loses it.
			m.Log.Warn("bridge: the refusal names the root_id, the reply goes top-level",
				"home", m.Home, "agent", sender, "seq", seq, "mm_root", root, "nats_root", *msg.Root, "error", err)
			props[m.Prefix+"nats_root"] = fmt.Sprintf("n1:%s:%d", m.Home, *msg.Root)
			root = ""
			pid, err = create("")
		}
		if err != nil {
			if errors.As(err, &refused) {
				// skipped by the reader for good: the copy op reports it, and of a
				// reply naming a Mattermost post also why (#1304)
				m.Copies.Record(m.Home, seq, Copy{Sender: sender, Attached: []string{},
					Refused: refuseAll(msg.Files, WhyRefused), Why: replyWhy(msg, WhyRefused)})
			}
			return err
		}
		m.answered(sender, root, msg)
		p = Post{ID: pid, RootID: root, Answers: m.askAnswers(msg), Asker: m.askerOf(msg, sender),
			Sender: sender, At: stamp(msg.At)}
		// Recorded before the position moves, so a copy request that sees
		// the position past it finds its entry (internal/files).
		m.Copies.Record(m.Home, seq, Copy{Sender: sender, PostID: pid, Attached: attached, Refused: refusedFiles})
	case message.Reaction, message.Unreaction:
		if msg.MMRef != "" {
			// Replies: counted under the Mattermost id; the map keeps no way
			// back from that post to this message.
			if msg.Kind == message.Reaction {
				err = m.react(ctx, sender, MMRef(mmTarget.ID), mmTarget.ID, msg.Emoji)
			} else {
				err = m.unreact(ctx, sender, MMRef(mmTarget.ID), mmTarget.ID, msg.Emoji)
			}
			if err != nil {
				return err
			}
			return m.save(ctx, seq, Post{})
		}
		target, ok, err := m.Store.Post(ctx, m.Home, *msg.Ref)
		if err != nil {
			return err
		}
		if !ok || target.ID == "" {
			// An entry without an id is a message that was refused or skipped.
			m.Log.Info("bridge: a reaction to an unknown post is skipped",
				"home", m.Home, "ref", *msg.Ref, "emoji", msg.Emoji)
			return m.save(ctx, seq, Post{})
		}
		if msg.Kind == message.Reaction {
			err = m.react(ctx, sender, SeqRef(*msg.Ref), target.ID, msg.Emoji)
		} else {
			err = m.unreact(ctx, sender, SeqRef(*msg.Ref), target.ID, msg.Emoji)
		}
		var refused *Refused
		if errors.As(err, &refused) {
			// RT-6.36 step 4: the copy it names is gone (deleted): skipped once,
			// the reader does not retry a refusal.
			m.Log.Info("bridge: a reaction on a post whose copy is gone is skipped",
				"home", m.Home, "agent", sender, "seq", seq, "ref", *msg.Ref, "mm_post", target.ID, "emoji", msg.Emoji, "error", err)
			return m.save(ctx, seq, Post{})
		}
		if err != nil {
			return err
		}
		// A reaction makes no post of its own; keep the target so the map
		// still answers for the sequence, and move on. The way back from the
		// post to its sequence stays the post's: Reaction keeps it from being
		// overwritten with this reaction's (#297).
		p = Post{ID: target.ID, RootID: target.RootID, Reaction: true}
	default:
		return errors.New("bridge: unknown message kind")
	}
	return m.save(ctx, seq, p)
}

// linkIDs is the text of a post of the channel cid as the copy shows it: first
// the link guard (RT-6.15 step 4, #627) writes out every link that is not what
// it shows, for any NATS client, then the post ids are linked, as it is without
// PostLinks. The guard runs first so the bridge's own permalinks, which the
// linker adds, are never guarded. Links make a text longer: one that would pass
// MaxPost keeps its ids as text (the guarded text, never the original), so Cut
// never ends a post inside a link.
func (m *Mirror) linkIDs(link func(string) string, text string) string {
	text = linkguard.Guard(text)
	if link == nil {
		return text
	}
	linked := link(text)
	// measured as it is posted: defusing a mention adds a character to each @
	if utf8.RuneCountInString(DefuseMentions(linked)) > MaxPost {
		return text
	}
	return linked
}

// linker is the session that links the ids of one post of the channel cid, its
// text and its ask's card under one bound (#723); nil without PostLinks.
func (m *Mirror) linker(ctx context.Context, cid string, msg message.Msg) (text, card func(string) string, done func()) {
	if m.PostLinks == nil {
		return nil, nil, func() {}
	}
	return m.PostLinks.Session(ctx, cid, m.requestOf(msg))
}

// own is the sender's own bot, nil for the bridge bot (RT-6.44).
func (m *Mirror) own(ctx context.Context, sender string) Sink {
	if m.Bots == nil {
		return nil
	}
	return m.Bots.Bot(ctx, sender, m.Home)
}

// failed drops the sender's bot client when Mattermost refused its token
// (401, 403): the bot is found and minted again after the backoff. A rate
// limit, a 5xx or a timeout keeps the client; the reader retries the message
// under the same bot.
func (m *Mirror) failed(sender string, err error) {
	if Revoked(err) {
		m.Bots.Forget(sender)
	}
}

// Revoked says Mattermost refused the token itself (401, 403), told by the
// status an error carries (mm.StatusError).
func Revoked(err error) bool {
	var st interface{ HTTPStatus() int }
	if !errors.As(err, &st) {
		return false
	}
	s := st.HTTPStatus()
	return s == 401 || s == 403
}

// react adds the sender's reaction: under its own bot, recorded so the
// removal goes to that bot whatever state it is in then; else under the
// bridge bot, which reacts once for all senders without one.
func (m *Mirror) react(ctx context.Context, sender, ref, post, emoji string) error {
	if own := m.own(ctx, sender); own != nil {
		err := own.React(ctx, post, emoji)
		m.failed(sender, err)
		if err != nil {
			return err
		}
		return m.Store.SetOwnReaction(ctx, m.Home, ref, emoji, sender, true)
	}
	return m.countedReact(ctx, sender, ref, post, emoji)
}

// countedReact counts sender in the bridge bot's reaction, which the first one
// counted sets.
func (m *Mirror) countedReact(ctx context.Context, sender, ref, post, emoji string) error {
	n, err := m.Store.Reaction(ctx, m.Home, ref, emoji, sender, true)
	if err != nil {
		return err
	}
	if n == 1 {
		if err := m.Sink.React(ctx, post, emoji); err != nil {
			// The set moved with the reaction; a refused one must not be
			// counted, so take it back before returning.
			if _, undo := m.Store.Reaction(ctx, m.Home, ref, emoji, sender, false); undo != nil {
				m.Log.Error("bridge: reaction count out of step", "post", post, "emoji", emoji)
			}
			return err
		}
	}
	return nil
}

// unreact removes the sender's reaction wherever it went: the own bot's, by
// its record, through Bots.Unreact (its client, or the admin account as the bot,
// so a bot in its backoff loses no removal), and the sender's place in the
// bridge bot's count, in case it reacted before its bot was there; the
// bridge bot's reaction goes when that count reaches 0. A reaction or post
// already gone (404) counts as removed; anything else is retried, each step
// idempotent.
func (m *Mirror) unreact(ctx context.Context, sender, ref, post, emoji string) error {
	had, err := m.Store.OwnReaction(ctx, m.Home, ref, emoji, sender)
	if err != nil {
		return err
	}
	if had {
		if m.Bots == nil {
			m.Log.Warn("bridge: an own bot's reaction stays: agent bots are off", "post", post, "emoji", emoji)
		} else if err := m.Bots.Unreact(ctx, sender, post, emoji); err != nil && !refused(err) {
			return err
		}
		if err := m.Store.SetOwnReaction(ctx, m.Home, ref, emoji, sender, false); err != nil {
			return err
		}
	}
	return m.countedUnreact(ctx, sender, ref, post, emoji)
}

// countedUnreact takes sender out of the bridge bot's reaction, which goes with
// the last one counted.
func (m *Mirror) countedUnreact(ctx context.Context, sender, ref, post, emoji string) error {
	n, err := m.Store.Reaction(ctx, m.Home, ref, emoji, sender, false)
	if err != nil {
		return err
	}
	if n == 0 {
		if err := m.Sink.Unreact(ctx, post, emoji); err != nil && !refused(err) {
			if _, undo := m.Store.Reaction(ctx, m.Home, ref, emoji, sender, true); undo != nil {
				m.Log.Error("bridge: reaction count out of step", "post", post, "emoji", emoji)
			}
			return err
		}
	}
	return nil
}

func refused(err error) bool {
	var r *Refused
	return errors.As(err, &r)
}

// save writes the map and the position although the reader may be stopping:
// a post that Mattermost accepted must be remembered, or a restart repeats it.
func (m *Mirror) save(ctx context.Context, seq uint64, p Post) error {
	sctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
	defer cancel()
	return m.Store.Save(sctx, m.Home, seq, p)
}

// senderProps keeps what a sender may carry through: keys with the bus props
// prefix and scalar values, without the keys the bridge itself sets (a forged
// system, nats_id, shown_as or nats_root must not reach Mattermost). Nothing
// else from Mattermost's own prop namespace passes, so no from_webhook, no
// override_username, no attachments. Too many bytes: the sender's props go.
func (m *Mirror) senderProps(in map[string]any) map[string]any {
	out := map[string]any{}
	for k, v := range in {
		if !strings.HasPrefix(k, m.Prefix) {
			continue
		}
		switch v.(type) {
		case string, bool, json.Number, float64, int, int64:
		default:
			continue
		}
		switch strings.TrimPrefix(k, m.Prefix) {
		case "system", "nats_id", "shown_as", "nats_root", debugCard, AnswerCardProp:
			continue
		}
		out[k] = v
	}
	if raw, err := json.Marshal(out); err != nil || len(raw) > MaxProps {
		return map[string]any{}
	}
	return out
}

// Attribution puts the sender above the text, as the bridge posts with one
// bot for every agent (the pilot's decision): a line of its own, so Markdown
// blocks and tables below it stay intact.
// SenderMark starts the sender line. The bridge strips it from every text, so
// a post cannot imitate the line: its own "**agent-other**" lacks the mark.
const SenderMark = "▍"

func Attribution(shown, text string) string {
	return attribution(shown, text, "")
}

// attribution is Attribution keeping the mention of keep (an ask's, ask.go).
func attribution(shown, text, keep string) string {
	// The sender line is ours and marked; the text cannot move it. Mentions in
	// the text would notify people through the bridge's bot, so every @ gets a
	// zero-width space after it. Cut after defusing, so the limit holds for what
	// is posted.
	return SenderMark + "**" + shown + "**\n\n" + posted(unmark(text), keep)
}

// unmark replaces SenderMark in a mirrored text, under the bridge bot and an
// agent's own bot alike, so no text imitates a sender line.
func unmark(text string) string { return strings.ReplaceAll(text, SenderMark, "▏") }

// Unmark is unmark for the other texts the bridge posts under an agent's own bot:
// the DM relay (RT-6.47) and the agent's reply to a person's DM (RT-6.67 step 11),
// so no such text carries the bridge's sender line.
func Unmark(text string) string { return unmark(text) }

// DefuseMentions makes @channel, @all and @name in a mirrored text plain text, as the MCP
// server reads a mention (RT-6.11 step 1, server._MENTION_RE): an @ that Mattermost would read
// as one gets a zero-width space after it, which is an @ that no letter or digit stands before
// and a letter or digit follows. Code is left as written (#827): a fenced block and a code span
// keep every @, Mattermost takes no mention from them, so a command copied from a post (a
// jsonpath `[?(@.name=="x")]`, `user@host`, `@choirbus/pi`) stays what it was. Code is only what is
// code beyond doubt (linkguard.CodeRanges, #1562): in doubt an @ is defused.
func DefuseMentions(text string) string { return defuse(text, -1) }

// defuse is DefuseMentions, but the @ at byte keep (an ask's own mention, ask.go) stays; with
// keep < 0 none does. An @ spelt as a character reference (`&#64;channel`) is one too (#1562).
func defuse(text string, keep int) string {
	text = linkguard.Spaced(text) // byte for byte as long, so keep stays
	if !strings.ContainsAny(text, "@&") {
		return text
	}
	code := linkguard.CodeRanges(text)
	var b strings.Builder
	b.Grow(len(text) + 8)
	for i := 0; i < len(text); {
		if len(code) > 0 && i >= code[0].From {
			b.WriteString(text[i:code[0].To])
			i, code = code[0].To, code[1:]
			continue
		}
		size, isAt := atSign(text[i:])
		b.WriteString(text[i : i+size])
		if isAt && i != keep && readAsMention(text, i, size) {
			b.WriteRune('\u200b')
		}
		i += size
	}
	return b.String()
}

// defuseAll defuses every mention of a text that another one puts in the middle of a
// line: what would be code on its own is none there.
func defuseAll(text string) string {
	text = linkguard.Spaced(text)
	var b strings.Builder
	for i := 0; i < len(text); {
		size, isAt := atSign(text[i:])
		b.WriteString(text[i : i+size])
		if isAt && readAsMention(text, i, size) {
			b.WriteRune('\u200b')
		}
		i += size
	}
	return b.String()
}

// atSign is the length of what a text starts with and whether that is an @, written as itself
// or as a character reference.
func atSign(text string) (int, bool) {
	if n, read := linkguard.Reference(text); n > 0 {
		return n, read == "@"
	}
	_, size := utf8.DecodeRuneInString(text)
	return size, text[0] == '@'
}

// readAsMention: the @ of size bytes at i starts something Mattermost reads as a mention: no
// letter or digit stands before it (so not `a@b.example`), an ASCII letter or digit follows
// (a name's start), as itself or as a character reference.
func readAsMention(text string, i, size int) bool {
	if i > 0 {
		prev, _ := utf8.DecodeLastRuneInString(text[:i])
		if unicode.IsLetter(prev) || unicode.IsDigit(prev) {
			return false
		}
	}
	rest := text[i+size:]
	if n, read := linkguard.Reference(rest); n > 0 {
		rest = read
	}
	return startsName(rest)
}

// startsName: an ASCII letter or digit is first.
func startsName(text string) bool {
	if text == "" {
		return false
	}
	c := text[0]
	return c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

// cutRoom is what a post's text may take beyond MaxPost once it is cut and guarded again:
// Mattermost refuses one above 16 383 characters, the sender line comes on top.
const cutRoom = 200

// posted is a text as a post holds it: its mentions defused but for keep's, then cut. A
// cut can take the backtick or the definition that made a mention code or a link
// harmless, so what was cut is guarded and defused again (#1562).
func posted(text, keep string) string {
	out := DefuseMentionsExcept(text, keep)
	if utf8.RuneCountInString(out) <= MaxPost {
		return out
	}
	for n := MaxPost; ; {
		cut := DefuseMentionsExcept(linkguard.Guard(cutTo(out, n)), keep)
		over := utf8.RuneCountInString(cut) - MaxPost - cutRoom
		if over <= 0 || n == 0 {
			return cut
		}
		n = max(n-over, 0)
	}
}

// Cut shortens text to MaxPost runes, with a mark when it did.
func Cut(text string) string {
	return cutTo(text, MaxPost)
}

func cutTo(text string, n int) string {
	if utf8.RuneCountInString(text) <= n {
		return text
	}
	return string([]rune(text)[:n]) + " …"
}

// replyWhy is the reason a copy's record keeps for a post that was not written: only a
// reply naming a Mattermost post has one (#1304).
func replyWhy(msg message.Msg, why string) string {
	if msg.MMRoot == "" {
		return ""
	}
	return why
}

// replyTarget checks the Mattermost post a reply or reaction names (target.go), and the
// thread's root a reply joins. skipped says the message was recorded and moved past: it
// failed the check, and a reply's copy record keeps the reason (#1304).
func (m *Mirror) replyTarget(ctx context.Context, cid, sender, linked string, seq uint64,
	msg message.Msg) (Target, bool, error) {
	named := msg.MMRoot + msg.MMRef
	if named == "" {
		return Target{}, false, nil
	}
	t, ok, err := m.target(ctx, cid, sender, linked, named)
	if err != nil {
		return Target{}, false, err
	}
	why, code := t.Why, t.Code
	if ok && msg.MMRoot != "" && t.RootID != "" {
		// A reply to a reply joins its thread: the thread's root passes the
		// same check, so no reply lands in another agent's thread.
		var rt Target
		rt, ok, err = m.target(ctx, cid, sender, linked, t.RootID)
		if err != nil {
			return Target{}, false, err
		}
		why, code = rt.Why, rt.Code
	}
	if ok {
		return t, false, nil
	}
	if msg.Kind == message.Post {
		m.Copies.Record(m.Home, seq, Copy{Sender: sender, Attached: []string{},
			Refused: refuseAll(msg.Files, WhyNotMirrored), Why: why})
	}
	return Target{}, true, m.skipRefused(ctx, sender, seq, msg, code)
}

// skipRefused moves past a refused message and then reports it (report.go).
func (m *Mirror) skipRefused(ctx context.Context, sender string, seq uint64, msg message.Msg, code string) error {
	if err := m.save(ctx, seq, Post{}); err != nil {
		return err
	}
	m.report(sender, seq, msg, code)
	return nil
}

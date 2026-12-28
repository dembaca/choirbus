package mirror

// An agent's answer to a person (#1786, RT-6.36 step 10): the first post of each
// agent in a thread after a person's last post there names the person and quotes
// that post's first line. A short answer goes into a violet card with the quote
// above it, the post's message left empty (the sender line of the bridge bot and a
// line on files not attached stay there); `fallback` carries it for a push
// notification, which appends an attachment's fallback to the message
// (server/channels/app/notification_push.go:952 in v12.1.1). Mattermost folds an
// attachment's text behind "Show more" past 200 px (webapp message_attachment.tsx:486
// in v12.1.1, :449 in v10.5.0), which the bridge cannot measure: an answer longer
// than maxCardAnswer characters or than maxCardLines lines, or with a block of its own
// (a list, a table, code, a heading, a quote), goes into the message under a heading
// and the quote instead, and one too long for a post with them stays a plain post.
// A post Mattermost refuses in either form goes once more as a plain post.
//
// The person's post is what the bridge itself carried onto NATS
// (`<bus>.hu.<home>.<anchor>`, RT-6.42 step 2: never a bot's), read by the home's
// reader in stream order before the agent's answer. What the reader did not see
// (a restart, a thread evicted) gives a plain post. The name and the quote are a
// person's text: links and domains become the word "link", Markdown is escaped,
// no @-mention takes effect.

import (
	"errors"
	"regexp"
	"strings"
	"sync"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

const (
	answerColor = "#7c4dff" // violet, apart from the asks' amber and red
	// AnswerCardProp (after the props prefix) marks the copy whose answer is in
	// its card, for the history read (internal/history); no sender may set it.
	AnswerCardProp = "answer_card"
	// MaxAnswerThreads bounds the threads the mirror keeps a person's last post
	// of; a new one past it drops the thread a person wrote in longest ago.
	MaxAnswerThreads = 1000
	// maxAnswerAgents bounds the agents per thread that used their card; past it
	// the thread is dropped, and its next answers go plain.
	maxAnswerAgents = 64
	// The 200 px of an attachment's text are 10 lines of 20 px. In a narrow
	// column (the thread's side panel, about 55 characters a line) a quote of
	// maxQuote takes 2 lines and the quote's margin one, the empty line one, and
	// an answer of maxCardAnswer at most 4 wrapped lines and 2 breaks: 9 in all.
	maxQuote      = 100
	maxCardAnswer = 200
	maxCardLines  = 3
	maxFallback   = 200
)

// blockRE finds what makes an answer a block of its own: a list item, a heading or
// a quote at a line's start, a table's pipe, a fence, an indented code line.
var blockRE = regexp.MustCompile("(?m)^[ \t]*(?:[-*+][ \t]|[0-9]+[.)][ \t]|#|>)|\\||```|~~~|^(?: {4}|\t)")

// linkRE is what may be a link in a quoted line: a URL with `://`, `mailto:` or
// `tel:`, a `www.` name, a bare domain (labels of letters, digits, `_` or `-`, the
// last of two letters or more: `README.md` too), each with what follows up to a
// space. It is the word "link" in the quote, unless an @ stands right before it
// (a mention, `@alice.smith`); `Status:offen` is none.
var linkRE = regexp.MustCompile(`(?i)\pL[\pL\pN+.-]*://\S*|(?:mailto|tel):\S+|www\.\S*|(?:[\pL\pN_-]+\.)+\pL{2,}\S*`)

// leadingMention is a post that starts, after a 👑 and its bus word, with an
// @-mention: work between agents, unless it names the person who asked.
var leadingMention = regexp.MustCompile("^\\s*(?:👑\\s*)?(?:`?[A-Z]{2,11}`?[\\s:·—–-]*)?@([A-Za-z0-9][A-Za-z0-9._-]*)")

// markdown escapes what would make a person's name or line Markdown.
var markdown = strings.NewReplacer(`\`, `\\`, "*", `\*`, "_", `\_`, "~", `\~`, "`", "\\`",
	"[", `\[`, "]", `\]`, "(", `\(`, ")", `\)`, "#", `\#`, ">", `\>`, "|", `\|`, "!", `\!`)

// lineEnds makes every line break one \n, U+2424 too, which the webapp takes as one
// (linkguard webOdd, RT-6.36 step 10).
var lineEnds = strings.NewReplacer("\r\n", "\n", "\r", "\n", "\u2424", "\n")

// noAnswer are the bus words (the host's flat `a2a_kind`) of posts that are work,
// not an answer to a person: they get no card and use none up.
var noAnswer = map[string]bool{"ACK": true, "PROGRESS": true, "WAITING": true, "HELLO": true,
	"IDLE": true, "BYE": true, "TASK": true, "DELEGATE": true, "HANDOVER": true,
	"ASSIGNMENTS": true, "CANCEL": true}

// question is a person's last post in a thread: the username as it is and
// escaped, and the quoted line.
type question struct {
	raw, name, line string
	at              uint64
	answered        map[string]bool
}

type answerCards struct {
	mu      sync.Mutex
	threads map[string]*question // by the Mattermost thread root
	tick    uint64
}

// PersonPosted keeps a person's post that the bridge carried into the home (the
// reader's `hu` subject): root is its Mattermost root, "" for a post that starts a
// thread, post its own id. Every agent may answer it with a card again.
func (m *Mirror) PersonPosted(root, post, name, text string) {
	if root == "" {
		root = post
	}
	if root == "" || !usernameRE.MatchString(name) {
		return
	}
	a := &m.asked
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.threads == nil {
		a.threads = map[string]*question{}
	}
	a.tick++
	if _, ok := a.threads[root]; !ok && len(a.threads) >= MaxAnswerThreads {
		a.evict()
	}
	a.threads[root] = &question{raw: name, name: markdown.Replace(name), line: quoteLine(text),
		at: a.tick, answered: map[string]bool{}}
}

// evict drops the thread whose person's post is the oldest.
func (a *answerCards) evict() {
	oldest, at := "", ^uint64(0)
	for root, q := range a.threads {
		if q.at < at {
			oldest, at = root, q.at
		}
	}
	delete(a.threads, oldest)
}

// open is the thread's question while sender has not answered it yet, else nil.
func (a *answerCards) open(sender, root string) *question {
	a.mu.Lock()
	defer a.mu.Unlock()
	q := a.threads[root]
	if q == nil || q.answered[sender] {
		return nil
	}
	return q
}

// answerIn is an agent's post as Handle has it before its create: its guarded text,
// its own cards and its props, which answerForm changes in place.
type answerIn struct {
	sender, root string
	msg          message.Msg
	text         *string
	cards        *[]any
	props        map[string]any
}

// answerUndo takes the answer form back for a plain post.
type answerUndo struct {
	in    answerIn
	plain string
	on    bool
	key   string
}

// answerForm makes an agent's post in a thread an answer: a short answer moves into
// a card, a long one gets the heading; none for a post that answers nobody, nor
// beside a card the post has already (a debug card).
func (m *Mirror) answerForm(in answerIn) *answerUndo {
	u := &answerUndo{in: in, plain: *in.text, key: m.Prefix + AnswerCardProp}
	q := m.asked.open(in.sender, in.root)
	if q == nil || !m.answers(q, in.msg, *in.cards) {
		return u
	}
	u.on = true
	if short(in.msg.Text) {
		*in.cards = []any{cardOf(q, *in.text)}
		in.props[u.key] = "1"
		*in.text = ""
		return u
	}
	*in.text = headed(q, *in.text)
	return u
}

// answers says the post can answer the person of q in an answer form. One that
// starts with a quote stays plain: Mattermost would join it to the person's quote.
func (m *Mirror) answers(q *question, msg message.Msg, cards []any) bool {
	if strings.HasPrefix(strings.TrimSpace(lineEnds.Replace(msg.Text)), ">") {
		return false
	}
	return cards == nil && m.askKind(msg) == "" && !m.noAnswer(msg) && !toAgent(msg.Text, q.raw)
}

// orPlain is create that posts the plain form: at top level (the thread's root is
// gone, RT-6.36 step 4) at once, and after Mattermost refused the answer form once,
// unless the refusal names the root, which its own fallback takes.
func (u *answerUndo) orPlain(create func(string) (string, error)) func(string) (string, error) {
	return func(root string) (string, error) {
		if root == "" {
			u.undo()
		}
		pid, err := create(root)
		var refused *Refused
		if !u.on || !errors.As(err, &refused) || strings.Contains(strings.ToLower(refused.Error()), "root") {
			return pid, err
		}
		u.undo()
		return create(root)
	}
}

func (u *answerUndo) undo() {
	if u.on {
		*u.in.text, *u.in.cards, u.on = u.plain, nil, false
		delete(u.in.props, "attachments")
		delete(u.in.props, u.key)
	}
}

// short says an answer fits a card unfolded.
func short(text string) bool {
	text = strings.TrimSpace(lineEnds.Replace(text))
	if utf8.RuneCountInString(text) > maxCardAnswer || strings.Count(text, "\n") >= maxCardLines {
		return false
	}
	return !blockRE.MatchString(text)
}

// toAgent says a post starts with an @-mention of someone other than the person
// who asked. The mirror cannot tell an agent's name from a person's cheaply, so any
// other name counts as an agent's.
func toAgent(text, person string) bool {
	m := leadingMention.FindStringSubmatch(text)
	// a `.` after the name ends the sentence, as for Mattermost's mention (`@alice.`)
	return m != nil && !strings.EqualFold(strings.TrimRight(m[1], "."), person)
}

func cardOf(q *question, text string) map[string]any {
	body := posted(unmark(text), "")
	fallback := cutTo(DefuseMentions(strings.Join(strings.Fields(body), " ")), maxFallback)
	return map[string]any{"color": answerColor, "title": "Answer to " + q.name,
		"fallback": "Answer to " + q.raw + ": " + fallback, "text": quoted(q) + body}
}

// headed is a long answer under its heading and quote, or as it is when the two
// would make it too long for a post.
func headed(q *question, text string) string {
	out := "#### 💬 Answer to " + q.name + "\n" + quoted(q) + text
	if utf8.RuneCountInString(DefuseMentions(out)) > MaxPost {
		return text
	}
	return out
}

// quoted is the quote and the empty line that parts it from the answer.
func quoted(q *question) string {
	if q.line == "" {
		return "\n"
	}
	return "> " + q.line + "\n\n"
}

// CardAnswer is the answer in a card's text: the text after the quote and its empty
// line (the history read's message, internal/history).
func CardAnswer(text string) string {
	if !strings.HasPrefix(text, "> ") {
		return strings.TrimPrefix(text, "\n")
	}
	_, after, _ := strings.Cut(text, "\n\n")
	return after
}

// answered uses up sender's card in the thread root once its post is in
// Mattermost, card or not; a post that answers nobody uses none.
func (m *Mirror) answered(sender, root string, msg message.Msg) {
	if m.noAnswer(msg) {
		return
	}
	a := &m.asked
	a.mu.Lock()
	defer a.mu.Unlock()
	q := a.threads[root]
	if q == nil || toAgent(msg.Text, q.raw) {
		return
	}
	q.answered[sender] = true
	if len(q.answered) >= maxAnswerAgents {
		delete(a.threads, root)
	}
}

// noAnswer says the post is a system reply of the server (`<prefix>system`, RT-6.16
// step 9: an agent's note on a request, on an absent agent) or its bus word marks
// work, not an answer.
func (m *Mirror) noAnswer(msg message.Msg) bool {
	if system, _ := msg.Props[m.Prefix+"system"].(bool); system {
		return true
	}
	k, _ := msg.Props[m.Prefix+askKind].(string)
	return noAnswer[strings.ToUpper(k)]
}

// unlinked is line with each match of linkRE the word "link", but one right after an @.
func unlinked(line string) string {
	var b strings.Builder
	last := 0
	for _, at := range linkRE.FindAllStringIndex(line, -1) {
		if at[0] > 0 && line[at[0]-1] == '@' {
			continue
		}
		b.WriteString(line[last:at[0]])
		b.WriteString("link")
		last = at[1]
	}
	b.WriteString(line[last:])
	return b.String()
}

// quoteLine is a text's first line that is not blank (any line end counts, a lone
// \r too), its links and domains the word "link", cut to maxQuote characters: the
// link guard, then every mention plain (code or not: escaped, nothing is code), no
// sender mark, its Markdown escaped.
func quoteLine(text string) string {
	line := ""
	for l := range strings.SplitSeq(linkguard.Spaced(lineEnds.Replace(text)), "\n") {
		if line = strings.TrimSpace(l); line != "" {
			break
		}
	}
	line = unlinked(line)
	if utf8.RuneCountInString(line) > maxQuote {
		line = string([]rune(line)[:maxQuote-1]) + "…"
	}
	return markdown.Replace(defuseAll(unmark(linkguard.Guard(line))))
}

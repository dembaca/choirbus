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
//
// The person's post is what the bridge itself carried onto NATS
// (`<bus>.hu.<home>.<anchor>`, RT-6.42 step 2: never a bot's), read by the home's
// reader in stream order before the agent's answer. What the reader did not see
// (a restart, a thread evicted) gives a plain post. The name and the quote are a
// person's text: Markdown in them is escaped, no mention stays live, links are
// guarded.

import (
	"regexp"
	"strings"
	"sync"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/linkguard"
	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

const (
	answerColor = "#7c4dff" // violet, apart from the asks' amber and red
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

// markdown escapes what would make a person's name or line Markdown.
var markdown = strings.NewReplacer(`\`, `\\`, "*", `\*`, "_", `\_`, "~", `\~`, "`", "\\`",
	"[", `\[`, "]", `\]`, "(", `\(`, ")", `\)`, "#", `\#`, ">", `\>`, "|", `\|`, "!", `\!`)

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

// answerForm is an agent's post in the Mattermost thread root as an answer: text is
// its guarded text, cards its own cards. A short answer moves into a card, a long
// one gets the heading; none for a status post, an ask or a reminder, nor beside a
// card the post has already (a debug card).
func (m *Mirror) answerForm(sender, root string, msg message.Msg, cards []any, text string) (string, []any) {
	q := m.asked.open(sender, root)
	if q == nil || cards != nil || m.askKind(msg) != "" || m.statusPost(msg) {
		return text, cards
	}
	if short(msg.Text) {
		return "", []any{cardOf(q, text)}
	}
	return headed(q, text), nil
}

// short says an answer fits a card unfolded.
func short(text string) bool {
	text = strings.TrimSpace(text)
	return utf8.RuneCountInString(text) <= maxCardAnswer && strings.Count(text, "\n") < maxCardLines &&
		!blockRE.MatchString(text)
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

func quoted(q *question) string {
	if q.line == "" {
		return "\n"
	}
	return "> " + q.line + "\n\n"
}

// answered uses up sender's card in the thread root once its post is in
// Mattermost, card or not; a status post uses none.
func (m *Mirror) answered(sender, root string, msg message.Msg) {
	if m.statusPost(msg) {
		return
	}
	a := &m.asked
	a.mu.Lock()
	defer a.mu.Unlock()
	q := a.threads[root]
	if q == nil {
		return
	}
	q.answered[sender] = true
	if len(q.answered) >= maxAnswerAgents {
		delete(a.threads, root)
	}
}

// statusPost says the post's bus word (the host's flat `a2a_kind`, taken from its
// first word) is ACK, PROGRESS or WAITING: a sign of work, no answer.
func (m *Mirror) statusPost(msg message.Msg) bool {
	k, _ := msg.Props[m.Prefix+askKind].(string)
	switch strings.ToUpper(k) {
	case "ACK", "PROGRESS", "WAITING":
		return true
	}
	return false
}

// quoteLine is a text's first line that is not blank, cut to maxQuote characters:
// the link guard first, then every mention plain (code or not: escaped, nothing is
// code), no sender mark, its Markdown escaped.
func quoteLine(text string) string {
	line := ""
	for l := range strings.SplitSeq(text, "\n") {
		if line = strings.TrimSpace(l); line != "" {
			break
		}
	}
	if utf8.RuneCountInString(line) > maxQuote {
		line = string([]rune(line)[:maxQuote-1]) + "…"
	}
	return markdown.Replace(defuseAll(unmark(linkguard.Guard(line))))
}

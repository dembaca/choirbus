package mirror

// An agent's answer to a person (#1786, RT-6.36 step 10): the first post of each
// agent in a thread after a person's last post there gets a violet card above
// nothing but a title and that post's first line as a quote. The answer stays the
// post's message, so a push notification, Mattermost's database search (it reads
// the message column alone) and a client that shows no attachments keep it whole,
// and no length decides where the answer goes. The quote is one line of at most
// maxQuote characters: far below the 200 px after which Mattermost folds an
// attachment's text behind "Show more" (webapp message_attachment.tsx:486 in
// v12.1.1, :449 in v10.5.0, maxHeight={200}).
//
// The person's post is what the bridge itself carried onto NATS
// (`<bus>.hu.<home>.<anchor>`, RT-6.42 step 2: never a bot's), read by the home's
// reader in stream order before the agent's answer. What the reader did not see
// (a restart, a thread evicted) gives no card: the post goes as it always does.

import (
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
	maxQuote        = 160
)

// question is a person's last post in a thread.
type question struct {
	name, line string
	at         uint64
	answered   map[string]bool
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
	a.threads[root] = &question{name: name, line: quoteLine(text), at: a.tick, answered: map[string]bool{}}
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

// answerCard is the card of an agent's answer in the Mattermost thread root, nil
// for none: not for a status post, an ask or a reminder, nor beside a card the post
// has already (a debug card).
func (m *Mirror) answerCard(sender, root string, msg message.Msg, cards []any) []any {
	q := m.asked.open(sender, root)
	if q == nil || cards != nil || m.askKind(msg) != "" || m.statusPost(msg) {
		return nil
	}
	title := "Answer to " + q.name
	card := map[string]any{"color": answerColor, "fallback": title, "title": title}
	if q.line != "" {
		card["text"] = "> " + q.line
	}
	return []any{card}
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

// quoteLine is a text's first line that is not blank, cut to maxQuote characters,
// as any mirrored text: the link guard first, then no mention, no sender mark.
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
	return DefuseMentions(unmark(linkguard.Guard(line)))
}

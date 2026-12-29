package mirror

// An agent's answer to a person (#1786, RT-6.36 step 10): the first post of each
// agent in a thread after a person's last post there names the person and quotes
// that post's first line. The answer, short or long, goes into a violet card: the
// quote is the card's text, the whole answer its one field's value, the post's
// message left empty (the sender line of the bridge bot and a line on files not
// attached stay there); `fallback` carries its start for a push notification, which
// appends an attachment's fallback to the message
// (server/channels/app/notification_push.go:952 in v12.1.1). Mattermost folds an
// attachment's text behind "Show more" past 200 px (webapp message_attachment.tsx:486
// in v12.1.1, :449 in v10.5.0), never its fields, which render Markdown in full
// (lists, tables, code): the answer is in a field so it is never folded. A leading
// bus word (`RESULT` · …) is left out of the card, not of the post on NATS. A card
// that would hold more than MaxCard characters stays a plain post, and a post
// Mattermost refuses as a card goes once more as a plain post.
//
// The person's post is what the bridge itself carried onto NATS
// (`<bus>.hu.<home>.<anchor>`, RT-6.42 step 2: never a bot's), read by the home's
// reader in stream order before the agent's answer, or their console remark
// (remarkAsked). What the reader did not see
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
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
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
	// The quote is the card's text, which Mattermost folds past 200 px (10 lines
	// of 20 px): maxQuote characters take 2 lines in a narrow column (the thread's
	// side panel, about 55 characters a line).
	maxQuote    = 100
	maxFallback = 200
)

// busWords are the bus's convention words (a2a.WORDS in the MCP server,
// docs/protocol.md), which a host writes as a post's first word.
var busWords = map[string]bool{"TASK": true, "DELEGATE": true, "ACK": true, "PROGRESS": true,
	"BLOCKED": true, "WAITING": true, "RESULT": true, "ANSWER": true, "DONE": true, "NO": true,
	"CANCEL": true, "HELLO": true, "IDLE": true, "BYE": true, "HANDOVER": true, "ASSIGNMENTS": true}

// keptWords are bus words that say something to a person ("NO – not trusted",
// "WAITING for approval"): the card keeps them.
var keptWords = map[string]bool{"NO": true, "BLOCKED": true, "WAITING": true, "CANCEL": true}

// wordMark is what parts a leading bus word from the rest: ` · ` or a colon, a dash
// with a space before and after it (`TASK-12` is a name), or a line break.
const wordMark = "[ \t]*[·:][ \t]*|[ \t]+[—–-][ \t]+|[ \t]*\n\\s*"

// leadingWords are a text's first word after an optional 👑 (group 1) with what
// parts it from the rest (group 3): the word (group 2) in backticks also before a
// space, a bare one only before a mark, since a bare word may start a sentence.
var leadingWords = []*regexp.Regexp{
	regexp.MustCompile("^\\s*(👑)?\\s*`([A-Z]{2,11})`(" + wordMark + "|[ \t]+)"),
	regexp.MustCompile("^\\s*(👑)?\\s*([A-Z]{2,11})(" + wordMark + ")"),
}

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
// escaped (for a remark without one, remarkAsked), and the quoted line.
type question struct {
	raw, name, line string
	at              uint64
	answered        map[string]bool
	remark          string    // the id of the console remark it is, "" for a post
	before          *question // what stood in the thread before it (trim)
}

// answersRemark is the flat prop (after the props prefix) by which the asking agent's
// server says which console remark its reply follows: the one it took (RT-6.11 step 14).
const answersRemark = "answers_remark"

// maxRemarks bounds the remarks kept in a thread, beside its last post.
const maxRemarks = 16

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
	m.asked.keep(root, &question{raw: name, name: markdown.Replace(name), line: quoteLine(text)})
}

// remarkAsked keeps a person's console remark (RT-6.42 step 16) as the last post of the
// Mattermost thread root, always over the one before, so no answer names the person of an
// earlier post. who is the copy's name: `@username`, or the anchor where no account is
// bound or none was found in time. Then the card shows the name the console wrote into the
// body, which nobody checked, never without the anchor, which NATS did. The bridge cannot
// tell whether the host took the remark (its writer may not be one the agent trusts): it
// counts only for a reply that names it (questionOf).
func (m *Mirror) remarkAsked(root, who string, in remarkIn) {
	if root == "" {
		return
	}
	q := &question{line: quoteLine(in.Text), remark: m.natsID(in.seq)}
	if name := strings.TrimPrefix(who, "@"); usernameRE.MatchString(name) {
		q.raw, q.name = name, markdown.Replace(name)
	} else {
		anchor := presence.OwnerAnchor(in.token)
		q.raw = defuseAll(unlinked(in.Name)) + " (" + anchor + ")"
		q.name = quoteLine(in.Name) + " (`" + anchor + "`)"
	}
	m.asked.keep(root, q)
}

// holds says the console remark with this id is among the thread's questions.
func (q *question) holds(remark string) bool {
	for ; q != nil; q = q.before {
		if q.remark == remark {
			return true
		}
	}
	return false
}

// keep makes q the thread's question, which every agent may answer with a card. A console
// remark that is kept already (its copy failed and is tried again) stays as it is, with who
// has answered it.
func (a *answerCards) keep(root string, q *question) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if q.remark != "" && a.threads[root].holds(q.remark) {
		return
	}
	if a.threads == nil {
		a.threads = map[string]*question{}
	}
	a.tick++
	if _, ok := a.threads[root]; !ok && len(a.threads) >= MaxAnswerThreads {
		a.evict()
	}
	q.before = a.threads[root]
	q.trim()
	q.at, q.answered = a.tick, map[string]bool{}
	a.threads[root] = q
}

// trim keeps the newest maxRemarks remarks and the last post, which remarks never push out.
func (q *question) trim() {
	last, remarks, posts := (*question)(nil), 0, 0
	for ; q != nil; q = q.before {
		count, most := &posts, 1
		if q.remark != "" {
			count, most = &remarks, maxRemarks
		}
		if *count++; *count > most {
			continue
		}
		if last != nil {
			last.before = q
		}
		last = q
	}
	last.before = nil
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

// questionOf is the question a reply answers: the console remark it names (taken, its
// answersRemark), also under a later post, else the thread's last post.
func (a *answerCards) questionOf(root, taken string) *question {
	var post *question
	for q := a.threads[root]; q != nil; q = q.before {
		if q.remark != "" && q.remark == taken {
			return q
		}
		if q.remark == "" && post == nil {
			post = q
		}
	}
	return post
}

// taken is the console remark msg follows by its agent's server, "" for none.
func (m *Mirror) taken(msg message.Msg) string {
	id, _ := msg.Props[m.Prefix+answersRemark].(string)
	return id
}

// open is the thread's question for a reply (questionOf) while sender has not answered it yet, else nil.
func (a *answerCards) open(sender, root, taken string) *question {
	a.mu.Lock()
	defer a.mu.Unlock()
	q := a.questionOf(root, taken)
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

// answerForm makes an agent's post in a thread an answer: it moves into a card; none
// for a post that answers nobody, nor beside a card the post has already (a debug
// card), nor for a card too long.
func (m *Mirror) answerForm(in answerIn) *answerUndo {
	u := &answerUndo{in: in, plain: *in.text, key: m.Prefix + AnswerCardProp}
	q := m.asked.open(in.sender, in.root, m.taken(in.msg))
	if q == nil || !m.answers(q, in.msg, *in.cards) {
		return u
	}
	card, size := cardOf(q, *in.text)
	if size > MaxCard {
		return u
	}
	u.on = true
	*in.cards = []any{card}
	in.props[u.key] = "1"
	*in.text = ""
	return u
}

// answers says the post can answer the person of q in a card. One that starts with a
// quote can: the person's quote is the card's text, the answer a field of its own.
func (m *Mirror) answers(q *question, msg message.Msg, cards []any) bool {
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

// toAgent says a post starts with an @-mention of someone other than the person
// who asked. The mirror cannot tell an agent's name from a person's cheaply, so any
// other name counts as an agent's.
func toAgent(text, person string) bool {
	m := leadingMention.FindStringSubmatch(text)
	// a `.` after the name ends the sentence, as for Mattermost's mention (`@alice.`)
	return m != nil && !strings.EqualFold(strings.TrimRight(m[1], "."), person)
}

// cardOf is the answer card and the characters it holds: the quote as its text, the
// answer without its leading bus word as its field's value.
func cardOf(q *question, text string) (map[string]any, int) {
	body := posted(unmark(withoutBusWord(text)), "")
	fallback := "Answer to " + q.raw + ": " + cutTo(DefuseMentions(strings.Join(strings.Fields(body), " ")), maxFallback)
	title, quote := "Answer to "+q.name, ""
	if q.line != "" {
		quote = "> " + q.line
	}
	size := 0
	for _, s := range []string{title, fallback, quote, body} {
		size += utf8.RuneCountInString(s)
	}
	return map[string]any{"color": answerColor, "title": title, "fallback": fallback, "text": quote,
		"fields": []any{map[string]any{"title": "", "value": body, "short": false}}}, size
}

// withoutBusWord is text without its leading bus word and what parts it from the
// rest; a 👑 before it stays, and a block after a line break stays on a line of its own.
func withoutBusWord(text string) string {
	m := leadingWord(text)
	if m == nil {
		return text
	}
	rest := text[len(m[0]):]
	if !dropped(m[2], rest) {
		return text
	}
	switch {
	case m[1] == "":
		return rest
	case strings.Contains(m[3], "\n"):
		return "👑\n\n" + rest
	}
	return "👑 " + rest
}

// leadingWord is the match of the first of leadingWords that fits text, or nil.
func leadingWord(text string) []string {
	for _, re := range leadingWords {
		if m := re.FindStringSubmatch(text); m != nil {
			return m
		}
	}
	return nil
}

// dropped says the card leaves out word before rest: a bus word that says nothing
// to a person, with something after it.
func dropped(word, rest string) bool {
	if strings.TrimSpace(rest) == "" {
		return false
	}
	return busWords[word] && !keptWords[word]
}

// AnswerOf is the answer an answer card holds (the history read's message,
// internal/history): its field's value, or for a card before 0.133.0 the text after
// the quote (CardAnswer).
func AnswerOf(card map[string]any) string {
	if fields, _ := card["fields"].([]any); len(fields) > 0 {
		f, _ := fields[0].(map[string]any)
		value, _ := f["value"].(string)
		return value
	}
	text, _ := card["text"].(string)
	return CardAnswer(text)
}

// CardAnswer is the answer in the text of a card before 0.133.0, which held the
// quote, an empty line and the answer: the text after the quote and its empty line.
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
	q := a.questionOf(root, m.taken(msg))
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

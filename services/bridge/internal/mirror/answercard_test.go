package mirror

import (
	"context"
	"fmt"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

const askedPost = "q1w2e3r4t5y6u7i8o9p0a1s2d3"

// answerMirror is a mirror whose sequence 1 is the copy of a person's post that
// starts a thread, and that person's question.
func cardMirror(t *testing.T) (*Mirror, *fakeSink) {
	m, sink, st := newMirror(t)
	st.posts[1] = Post{ID: askedPost}
	m.PersonPosted("", askedPost, "alice", "\n  What is the state of #12?  \nmore lines")
	return m, sink
}

var cardSeq uint64 = 100

// reply mirrors a post of sender in the person's thread and returns its copy's
// text and its cards.
// cardRig is a mirror and its sink for one test.
type cardRig struct {
	t    *testing.T
	m    *Mirror
	sink *fakeSink
}

func (r cardRig) answer(sender, text string, props map[string]any) (string, []any) {
	t, m, sink := r.t, r.m, r.sink
	t.Helper()
	cardSeq++
	root := uint64(1)
	if props == nil {
		props = map[string]any{}
	}
	msg := message.Msg{Kind: message.Post, Text: text, Root: &root, Props: props}
	if err := m.Handle(context.Background(), channel, sender, cardSeq, msg); err != nil {
		t.Fatal(err)
	}
	p := sink.posts[len(sink.posts)-1]
	cards, _ := p.props["attachments"].([]any)
	return p.text, cards
}

func answerCardOf(t *testing.T, cards []any) map[string]any {
	t.Helper()
	if len(cards) != 1 {
		t.Fatalf("want one card, got %v", cards)
	}
	c := cards[0].(map[string]any)
	if c["color"] != answerColor || c["title"] != "Answer to alice" {
		t.Fatalf("not the answer card: %v", c)
	}
	return c
}

// RT-6.36 step 10: ACK, PROGRESS and WAITING are plain and leave the card for the answer.
func TestAStatusPostIsPlainAndKeepsTheCard(t *testing.T) {
	m, sink := cardMirror(t)
	for _, k := range []string{"ack", "PROGRESS", "waiting"} {
		if _, cards := (cardRig{t, m, sink}).answer("agent-a", k+" on it", map[string]any{"a2a.a2a_kind": k}); cards != nil {
			t.Fatalf("%s got a card: %v", k, cards)
		}
	}
	_, cards := (cardRig{t, m, sink}).answer("agent-a", "here it is", nil)
	answerCardOf(t, cards)
}

// RT-6.36 step 10: each agent has its own card, and a person's new post opens them again.
func TestEachAgentAndEachNewPostOfThePersonGetsACard(t *testing.T) {
	m, sink := cardMirror(t)
	_, a := (cardRig{t, m, sink}).answer("agent-a", "one", nil)
	_, b := (cardRig{t, m, sink}).answer("agent-b", "two", nil)
	answerCardOf(t, a)
	answerCardOf(t, b)
	m.PersonPosted(askedPost, "w1w2e3r4t5y6u7i8o9p0a1s2d3", "alice", "and now?")
	_, again := (cardRig{t, m, sink}).answer("agent-a", "three", nil)
	if c := answerCardOf(t, again); c["text"] != "> and now?\n\nthree" {
		t.Fatalf("the quote is the person's last post: %v", c)
	}
}

// RT-6.36 step 10: without the question (a restart, another thread) the post is plain.
func TestAnUnknownQuestionGivesAPlainPost(t *testing.T) {
	m, sink, st := newMirror(t)
	st.posts[1] = Post{ID: askedPost}
	if _, cards := (cardRig{t, m, sink}).answer("agent-a", "answer", nil); cards != nil {
		t.Fatalf("no question known, yet a card: %v", cards)
	}
	m.PersonPosted("", "e1w2e3r4t5y6u7i8o9p0a1s2d3", "alice", "elsewhere")
	if _, cards := (cardRig{t, m, sink}).answer("agent-a", "answer", nil); cards != nil {
		t.Fatalf("a question of another thread: %v", cards)
	}
	m.PersonPosted("", askedPost, "Not A Name", "bad name")
	if _, cards := (cardRig{t, m, sink}).answer("agent-a", "answer", nil); cards != nil {
		t.Fatalf("a name that is no username: %v", cards)
	}
}

// RT-6.36 step 10: a reminder and a post with a debug card stay as they are, and
// use up the agent's card.
func TestARemindersAndADebugCardsPostStayUnchanged(t *testing.T) {
	m, sink := cardMirror(t)
	if _, cards := (cardRig{t, m, sink}).answer("agent-a", "reminder", map[string]any{"a2a.a2a_kind": "reminder"}); cards != nil {
		t.Fatalf("a reminder got a card: %v", cards)
	}
	debug := `{"color":"#8b8b8b","title":"debug","fallback":"MCP debug","text":"t"}`
	_, cards := (cardRig{t, m, sink}).answer("agent-b", "with debug", map[string]any{"a2a.debug_card": debug})
	if len(cards) != 1 || cards[0].(map[string]any)["title"] != "debug" {
		t.Fatalf("the debug card alone: %v", cards)
	}
	if _, cards := (cardRig{t, m, sink}).answer("agent-b", "next", nil); cards != nil {
		t.Fatalf("the debug card's post used the card: %v", cards)
	}
}

// RT-6.36 step 10: the memory keeps MaxAnswerThreads threads and drops the one a
// person wrote in longest ago; a new post keeps its thread.
func TestTheQuestionsAreBounded(t *testing.T) {
	m, sink := cardMirror(t)
	for i := range MaxAnswerThreads - 1 {
		m.PersonPosted("", fmt.Sprintf("t%025d", i), "bob", "q")
	}
	m.PersonPosted(askedPost, "z1w2e3r4t5y6u7i8o9p0a1s2d3", "alice", "still here") // refreshes the oldest
	m.PersonPosted("", "n0000000000000000000000000", "bob", "one more")
	if len(m.asked.threads) != MaxAnswerThreads {
		t.Fatalf("%d threads kept", len(m.asked.threads))
	}
	if _, ok := m.asked.threads[fmt.Sprintf("t%025d", 0)]; ok {
		t.Fatal("the oldest thread is kept")
	}
	_, cards := (cardRig{t, m, sink}).answer("agent-a", "answer", nil)
	answerCardOf(t, cards)
	m.PersonPosted("", "n1000000000000000000000000", "bob", "and one")
	if _, ok := m.asked.threads[fmt.Sprintf("t%025d", 1)]; ok {
		t.Fatal("the next oldest thread is kept")
	}
}

// RT-6.36 step 10: an agent's first short answer after a person's post goes into a card
// under the question's first line as a quote, its fallback for push; the message is
// empty but for the bridge bot's sender line; the next post is plain.
func TestTheFirstShortAnswerAfterAPersonsPostIsACard(t *testing.T) {
	m, sink := cardMirror(t)
	text, cards := (cardRig{t, m, sink}).answer("agent-a", "RESULT all green @bob", map[string]any{"a2a.a2a_kind": "result"})
	c := answerCardOf(t, cards)
	if c["text"] != "> What is the state of \\#12?\n\nRESULT all green @\u200bbob" {
		t.Fatalf("card text: %q", c["text"])
	}
	if c["fallback"] != "Answer to alice: RESULT all green @\u200bbob" {
		t.Fatalf("fallback: %q", c["fallback"])
	}
	if text != SenderMark+"**agent-a**\n\n" {
		t.Fatalf("the message holds the answer: %q", text)
	}
	if sink.posts[0].root != askedPost {
		t.Fatalf("root %q", sink.posts[0].root)
	}
	if _, cards := (cardRig{t, m, sink}).answer("agent-a", "and one more thing", nil); cards != nil {
		t.Fatalf("a second post is plain: %v", cards)
	}
}

// RT-6.36 step 10: an answer that would fold in a card, or holds a block, goes into the
// message: the heading, the quote, an empty line, the answer; no card.
func TestALongAnswerIsHeadedInTheMessage(t *testing.T) {
	for name, long := range map[string]string{
		"length": strings.Repeat("word ", 41),
		"lines":  "one\ntwo\nthree\nfour",
		"list":   "see:\n- a",
		"number": "1. first",
		"table":  "a | b",
		"code":   "run ```x```",
		"head":   "# Title",
	} {
		m, sink := cardMirror(t)
		text, cards := (cardRig{t, m, sink}).answer("agent-a", long, nil)
		if cards != nil {
			t.Fatalf("%s: a card: %v", name, cards)
		}
		want := SenderMark + "**agent-a**\n\n#### 💬 Answer to alice\n> What is the state of \\#12?\n\n" + long
		if text != want {
			t.Fatalf("%s: %q", name, text)
		}
	}
	if !short("one\ntwo\nthree") || !short(strings.Repeat("x", maxCardAnswer)) {
		t.Fatal("a short answer is long")
	}
}

// RT-6.36 step 10: an answer too long for a post with its heading stays a plain post.
func TestAnAnswerTooLongForTheHeadingIsPlain(t *testing.T) {
	m, sink := cardMirror(t)
	long := strings.Repeat("x", MaxPost-10)
	text, cards := (cardRig{t, m, sink}).answer("agent-a", long, nil)
	if cards != nil || text != SenderMark+"**agent-a**\n\n"+long {
		t.Fatalf("not plain: %d runes, %v", len(text), cards)
	}
	if _, cards := (cardRig{t, m, sink}).answer("agent-a", "next", nil); cards != nil {
		t.Fatal("the plain answer did not use the card")
	}
}

// RT-6.36 step 10, RT-6.15 step 4: in the quote no @-mention takes effect, no link stays
// name and is no Markdown, in the card and under the heading.
func TestTheQuoteIsNeutralised(t *testing.T) {
	raw := "@channel `@bob` **b** _i_ ~s~ ![i](u) [https://good.example](https://evil.example) #t |x| ▍**x**"
	for _, reply := range []string{"short", strings.Repeat("long ", 60)} {
		m, sink, st := newMirror(t)
		st.posts[1] = Post{ID: askedPost}
		m.PersonPosted("", askedPost, "alice", raw)
		text, cards := (cardRig{t, m, sink}).answer("agent-a", reply, nil)
		quote := text
		if cards != nil {
			quote = answerCardOf(t, cards)["text"].(string)
		}
		quote = strings.SplitN(strings.SplitN(quote, "> ", 2)[1], "\n", 2)[0]
		for _, live := range []string{"@channel", "@bob", "](", "**", "![", SenderMark, " #t", " |x"} {
			if strings.Contains(quote, live) {
				t.Fatalf("%q stays live in %q", live, quote)
			}
		}
		for _, escaped := range []string{"\\`", "\\*\\*b\\*\\*", "\\_i\\_", "\\~s\\~", "\\!\\[i\\]", "\\#t", "\\|x\\|"} {
			if !strings.Contains(quote, escaped) {
				t.Fatalf("%q not escaped in %q", escaped, quote)
			}
		}
		if strings.Contains(quote, "example") || !strings.Contains(quote, "link") {
			t.Fatalf("a link stays in %q", quote)
		}
	}
}

// RT-6.36 step 10: the quote is one line cut with an ellipsis.
func TestTheQuoteIsCut(t *testing.T) {
	if q := quoteLine("\n\n" + strings.Repeat("q", 500) + "\nmore"); len([]rune(q)) != maxQuote || !strings.HasSuffix(q, "…") {
		t.Fatalf("%d runes: %q", len([]rune(q)), q)
	}
}

// RT-6.36 step 10: the person's name is no Markdown in the card's title and the heading.
func TestTheNameIsEscaped(t *testing.T) {
	for _, reply := range []string{"short", strings.Repeat("long ", 60)} {
		m, sink, st := newMirror(t)
		st.posts[1] = Post{ID: askedPost}
		m.PersonPosted("", askedPost, "a_b_c", "q")
		text, cards := (cardRig{t, m, sink}).answer("agent-a", reply, nil)
		if cards != nil {
			c := cards[0].(map[string]any)
			if c["title"] != "Answer to a\\_b\\_c" || !strings.HasPrefix(c["fallback"].(string), "Answer to a_b_c: ") {
				t.Fatalf("card: %v", c)
			}
			continue
		}
		if !strings.Contains(text, "#### 💬 Answer to a\\_b\\_c\n") {
			t.Fatalf("heading: %q", text)
		}
	}
}

// RT-6.36 step 10: a refused answer form goes once more as a plain post.
func TestARefusedAnswerFormGoesPlain(t *testing.T) {
	for _, reply := range []string{"short", strings.Repeat("long ", 60)} {
		m, sink := cardMirror(t)
		sink.refuse = func(text string, props map[string]any) bool {
			return props["attachments"] != nil || strings.Contains(text, "Answer to")
		}
		text, cards := (cardRig{t, m, sink}).answer("agent-a", reply, nil)
		if cards != nil || text != SenderMark+"**agent-a**\n\n"+reply || sink.posts[0].props["a2a."+AnswerCardProp] != nil {
			t.Fatalf("not plain: %q %v", text, cards)
		}
	}
}

// RT-6.36 steps 4 and 10: a question whose root is gone gets the reply at top level, plain.
func TestAnAnswerWhoseRootIsGoneIsPlainAtTopLevel(t *testing.T) {
	m, sink := cardMirror(t)
	sink.badRoot = askedPost
	text, cards := (cardRig{t, m, sink}).answer("agent-a", "short", nil)
	if cards != nil || text != SenderMark+"**agent-a**\n\nshort" || sink.posts[0].root != "" {
		t.Fatalf("not plain at top level: %q %v %q", text, cards, sink.posts[0].root)
	}
}

// RT-6.36 step 10: the bus words of work and a post to another agent are plain and use
// no card up; a post that names the person who asked is an answer.
func TestWorkBetweenAgentsIsPlain(t *testing.T) {
	m, sink := cardMirror(t)
	r := cardRig{t, m, sink}
	for _, k := range []string{"hello", "IDLE", "bye", "TASK", "delegate", "HANDOVER", "assignments", "CANCEL"} {
		if _, cards := r.answer("agent-a", k+" x", map[string]any{"a2a.a2a_kind": k}); cards != nil {
			t.Fatalf("%s got a card", k)
		}
	}
	for _, text := range []string{"@agent-b please look", "👑 `RESULT` · @agent-b done", "RESULT: @agent-b ok"} {
		if _, cards := r.answer("agent-a", text, nil); cards != nil {
			t.Fatalf("%q got a card", text)
		}
	}
	_, cards := r.answer("agent-a", "`RESULT` · @alice done", nil)
	answerCardOf(t, cards)
}

// RT-6.36 step 10: a lone \r ends the quoted line as \n does.
func TestACarriageReturnEndsTheQuote(t *testing.T) {
	if q := quoteLine("Is it ok?\r\rYes, approved: run it"); q != "Is it ok?" {
		t.Fatalf("quote %q", q)
	}
}

// RT-6.36 step 10: U+2424, a line break in the webapp, ends the quoted line too.
func TestTheWebappsLineBreakEndsTheQuote(t *testing.T) {
	if q := quoteLine("Is it ok?\u2424\u2424Yes, approved: run it"); q != "Is it ok?" {
		t.Fatalf("quote %q", q)
	}
}

// RT-6.36 step 10: an answer that opens with U+2424 and a quote stays plain.
func TestAnAnswerQuotingAfterTheWebappsLineBreakStaysPlain(t *testing.T) {
	m, sink := cardMirror(t)
	if _, cards := (cardRig{t, m, sink}).answer("agent-a", "\u2424> yes", nil); cards != nil {
		t.Fatalf("a card: %v", cards)
	}
}

// RT-6.36 step 10: no link and no domain in the quote, and none cut in half.
func TestTheQuoteHoldsNoLink(t *testing.T) {
	for in, want := range map[string]string{
		"see https://x.example/a#issuecomment-5 now": "see link now",
		"evil.example_.good.example":                 "link",
		"visit foo.example.com/path or www.x.yz":     "visit link or link",
		"mail me: mailto:a@b.example":                "mail me: link",
	} {
		if q := quoteLine(in); q != want {
			t.Fatalf("%q: quote %q", in, q)
		}
	}
	q := quoteLine(strings.Repeat("a", 97) + " https://long.example/path")
	if strings.Contains(q, "http") || strings.Contains(q, "long") || !strings.HasSuffix(q, "…") {
		t.Fatalf("a URL at the cut: %q", q)
	}
}

// RT-6.36 step 10: no sender sets the mark of the answer card.
func TestNoSenderSetsTheAnswerCardsMark(t *testing.T) {
	m, sink, _ := newMirror(t)
	msg := message.Msg{Kind: message.Post, Text: "hi", Props: map[string]any{"a2a." + AnswerCardProp: "1"}}
	if err := m.Handle(context.Background(), channel, "agent-a", 9, msg); err != nil {
		t.Fatal(err)
	}
	if _, ok := sink.posts[0].props["a2a."+AnswerCardProp]; ok {
		t.Fatal("a forged mark passed")
	}
}

// RT-6.36 step 10: the history read's answer is the card's text without the quote.
func TestCardAnswer(t *testing.T) {
	if a := CardAnswer("> q\n\nall\n\ngreen"); a != "all\n\ngreen" {
		t.Fatalf("%q", a)
	}
	if a := CardAnswer("\nall"); a != "all" {
		t.Fatalf("%q", a)
	}
}

// RT-6.36 step 10: a system reply of the server stays plain and leaves the answer to
// the agent's real one.
func TestASystemReplyIsPlainAndKeepsTheCard(t *testing.T) {
	m, sink := cardMirror(t)
	r := cardRig{t, m, sink}
	note := "This agent asked its person about this request."
	if _, cards := r.answer("agent-a", note, map[string]any{"a2a.system": true}); cards != nil {
		t.Fatalf("a system reply got a card: %v", cards)
	}
	_, cards := r.answer("agent-a", "here it is", nil)
	answerCardOf(t, cards)
}

// RT-6.36 step 10: an answer that starts with a quote stays plain, and is the answer.
func TestAnAnswerStartingWithAQuoteIsPlain(t *testing.T) {
	m, sink := cardMirror(t)
	r := cardRig{t, m, sink}
	text, cards := r.answer("agent-a", "> you said\nyes", nil)
	if cards != nil || text != SenderMark+"**agent-a**\n\n> you said\nyes" {
		t.Fatalf("not plain: %q %v", text, cards)
	}
	if _, cards := r.answer("agent-a", "next", nil); cards != nil {
		t.Fatal("the quoting answer did not use the card")
	}
}

// RT-6.36 step 10: a mention of the person who asked with a full stop after it is hers.
func TestAMentionOfTheAskerWithAFullStopIsAnAnswer(t *testing.T) {
	m, sink := cardMirror(t)
	_, cards := (cardRig{t, m, sink}).answer("agent-a", "@alice. ja", nil)
	answerCardOf(t, cards)
}

// RT-6.36 step 10: what becomes "link" in the quote, and what stays.
func TestTheLinkRules(t *testing.T) {
	for in, want := range map[string]string{
		"https://x.example/a":    "link",
		"mailto:a@b.example":     "link",
		"tel:+4930123":           "link",
		"Status:offen":           "Status:offen",
		"@alice.smith":           "@\u200balice.smith",
		"evil.example":           "link",
		"README.md":              "link",
		"пример.рф/pfad":         "link",
		"www.a/":                 "link",
		"ask @alice.smith first": "ask @\u200balice.smith first",
	} {
		if q := quoteLine(in); q != want {
			t.Fatalf("%q: quote %q, want %q", in, q, want)
		}
	}
}

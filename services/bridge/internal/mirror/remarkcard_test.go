package mirror

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

// remarkCard is a mirror whose ask n1:home:7 holds a post of bob in its thread:
// the person every card must not name once somebody else wrote a remark.
func remarkCard(t *testing.T) (*Mirror, *fakeSink) {
	t.Helper()
	m, sink, _, _ := answerMirror(t)
	m.PersonPosted("askpost", "bobspost", "bob", "bob's question")
	return m, sink
}

// answerTo is the card of agent-a's next post in the ask's thread, which its server says
// follows the remark numbered took (0: none).
func answerTo(t *testing.T, m *Mirror, sink *fakeSink, seq, took uint64) map[string]any {
	t.Helper()
	root := uint64(7)
	msg := message.Msg{Kind: message.Post, Text: "`ANSWER` · on Monday", Root: &root,
		Props: map[string]any{m.Prefix + "a2a_kind": "ANSWER"}}
	if took != 0 {
		msg.Props[m.Prefix+"answers_remark"] = m.natsID(took)
	}
	if err := m.Handle(context.Background(), channel, "agent-a", seq, msg); err != nil {
		t.Fatal(err)
	}
	cards, _ := sink.posts[len(sink.posts)-1].props["attachments"].([]any)
	if len(cards) != 1 {
		t.Fatalf("no answer card: %+v", sink.posts[len(sink.posts)-1])
	}
	return cards[0].(map[string]any)
}

func wantCard(t *testing.T, c map[string]any, title, fallback, quote string) {
	t.Helper()
	if c["title"] != title || c["fallback"] != fallback || c["text"] != quote {
		t.Errorf("card %q, %q, %q; want %q, %q, %q", c["title"], c["fallback"], c["text"], title, fallback, quote)
	}
	if strings.Contains(fmt.Sprint(c), "bob") {
		t.Errorf("the card names the person before: %v", c)
	}
}

// RT-6.42 step 16, RT-6.36 step 10: the answer after a remark names the remark's person.
func TestTheAnswerAfterARemarkNamesItsPerson(t *testing.T) {
	m, sink := remarkCard(t)
	consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "When?\nSoon?")})
	wantCard(t, answerTo(t, m, sink, 10, 9), "Answer to alice", "Answer to alice: on Monday", "> When?")
}

// A person without a bound account, or whose account's name is not found in time: the
// console's name beside the anchor, never the person who wrote before.
func TestTheAnswerToAPersonWithoutAnAccountNeverNamesThePersonBefore(t *testing.T) {
	for why, set := range map[string]func(*Mirror){
		"no account bound":    func(m *Mirror) { m.Owners = fakeOwners{} },
		"the account is gone": func(m *Mirror) { m.Usernames = fakeUsernames{names: map[string]string{}} },
		"an odd account name": func(m *Mirror) { m.Usernames = fakeUsernames{names: map[string]string{"uid-alice": "A B"}} },
		"the lookup ran out": func(m *Mirror) {
			m.Owners = fakeOwners{behind: true}
			m.lookup = lookupState{seq: 9, since: answeredAt.Add(-time.Hour)}
		},
	} {
		t.Run(why, func(t *testing.T) {
			m, sink := remarkCard(t)
			set(m)
			consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "When?")})
			wantCard(t, answerTo(t, m, sink, 10, 9), "Answer to Mallory (`alice.k`)",
				"Answer to Mallory (alice.k): on Monday", "> When?")
		})
	}
}

// The console's name is a person's text: no mention, link or Markdown of it takes effect,
// and it cannot pass for a bound account.
func TestTheConsolesNameIsDefusedOnTheCard(t *testing.T) {
	m, sink := remarkCard(t)
	m.Owners = fakeOwners{}
	body := strings.Replace(string(remarkBody(7, "When?")), "Mallory", "@all *x* `y` evil.example", 1)
	consoleRemark(t, m, sent{seq: 9, body: []byte(body)})
	c := answerTo(t, m, sink, 10, 9)
	wantCard(t, c, "Answer to @\u200ball \\*x\\* \\`y\\` link (`alice.k`)",
		"Answer to @\u200ball *x* `y` link (alice.k): on Monday", "> When?")
}

// A remark beyond the person's copies of a minute reached the agent all the same.
func TestARemarkThatIsNotCopiedStillNamesItsPersonOnTheCard(t *testing.T) {
	m, sink := remarkCard(t)
	for i := range RemarkCopiesPerMinute {
		consoleRemark(t, m, sent{seq: uint64(20 + i), body: remarkBody(7, "more")})
	}
	m.PersonPosted("askpost", "bobspost2", "bob", "bob again")
	copies := len(sink.posts)
	consoleRemark(t, m, sent{seq: 40, body: remarkBody(7, "the last")})
	if len(sink.posts) != copies {
		t.Fatalf("copied beyond the bound: %+v", sink.posts[copies:])
	}
	wantCard(t, answerTo(t, m, sink, 41, 40), "Answer to alice", "Answer to alice: on Monday", "> the last")
}

// Somebody posts after the remark the host took: the reply that names the remark is its
// writer's, and the next one, which names none, answers the post.
func TestAReplyThatNamesARemarkAnswersItUnderALaterPost(t *testing.T) {
	m, sink := remarkCard(t)
	consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "When?")})
	m.PersonPosted("askpost", "bobspost2", "bob", "bob again")
	wantCard(t, answerTo(t, m, sink, 10, 9), "Answer to alice", "Answer to alice: on Monday", "> When?")
	if c := answerTo(t, m, sink, 11, 0); c["title"] != "Answer to bob" || c["text"] != "> bob again" {
		t.Errorf("card %v", c)
	}
}

// A reply names a remark the bridge does not hold: a plain post, no person named, nothing quoted.
func TestAReplyToARemarkNotHeldIsAPlainPost(t *testing.T) {
	for why, lose := range map[string]func(*testing.T, *Mirror){
		"pushed out by later ones": func(t *testing.T, m *Mirror) {
			consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "When?")})
			for i := range uint64(maxRemarks) {
				consoleRemark(t, m, sent{seq: 20 + i, body: remarkBody(7, "more")})
			}
		},
		"the bridge restarted": func(t *testing.T, m *Mirror) {
			consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "When?")})
			m.asked = answerCards{}
			m.PersonPosted("askpost", "bobspost2", "bob", "bob again")
		},
	} {
		t.Run(why, func(t *testing.T) {
			m, sink := remarkCard(t)
			lose(t, m)
			root := uint64(7)
			msg := message.Msg{Kind: message.Post, Text: "on Monday", Root: &root,
				Props: map[string]any{m.Prefix + "answers_remark": m.natsID(9)}}
			if err := m.Handle(context.Background(), channel, "agent-a", 50, msg); err != nil {
				t.Fatal(err)
			}
			p := sink.posts[len(sink.posts)-1]
			if p.props["attachments"] != nil || !strings.Contains(p.text, "on Monday") ||
				strings.Contains(p.text, "bob") || strings.Contains(p.text, "alice") {
				t.Errorf("not a plain post: %+v", p)
			}
			if c := answerTo(t, m, sink, 51, 0); c["title"] != "Answer to bob" {
				t.Errorf("the reply to the last post: %v", c)
			}
		})
	}
}

// The copy failed and is tried again: an agent that answered in between gets no second card.
func TestARemarkCopiedAtTheSecondTryGivesOneCard(t *testing.T) {
	m, sink := remarkCard(t)
	body := remarkBody(7, "When?")
	sink.err = errors.New("Mattermost is away")
	if err := m.ConsoleRemark(context.Background(), channel, "alice~k", 9, answeredAt, body); err == nil {
		t.Fatal("the copy did not fail")
	}
	sink.err = nil
	wantCard(t, answerTo(t, m, sink, 10, 9), "Answer to alice", "Answer to alice: on Monday", "> When?")
	copies := len(sink.posts)
	consoleRemark(t, m, sent{seq: 9, body: body})
	if len(sink.posts) != copies+1 {
		t.Fatalf("not copied at the second try: %+v", sink.posts[copies:])
	}
	root := uint64(7)
	msg := message.Msg{Kind: message.Post, Text: "and on Tuesday", Root: &root,
		Props: map[string]any{m.Prefix + "answers_remark": m.natsID(9)}}
	if err := m.Handle(context.Background(), channel, "agent-a", 11, msg); err != nil {
		t.Fatal(err)
	}
	if p := sink.posts[len(sink.posts)-1]; p.props["attachments"] != nil {
		t.Errorf("a second card: %+v", p)
	}
}

// A remark the asking agent's server dropped (its writer is not one the agent trusts, the ask was
// over) reached nobody: the reply does not name it, and the card names whom it did answer.
func TestTheCardNeverNamesTheWriterOfARemarkTheHostDropped(t *testing.T) {
	want := func(t *testing.T, c map[string]any, title, quote string) {
		t.Helper()
		if c["title"] != title || c["text"] != quote || strings.Contains(fmt.Sprint(c), "Mallory") ||
			strings.Contains(fmt.Sprint(c), "secret") {
			t.Errorf("card %v; want %q, %q", c, title, quote)
		}
	}
	mallory := func(t *testing.T, m *Mirror, seq uint64) {
		t.Helper()
		m.Owners = fakeOwners{}
		consoleRemark(t, m, sent{seq: seq, body: remarkBody(7, "secret")})
	}
	t.Run("a post before it", func(t *testing.T) {
		m, sink := remarkCard(t)
		mallory(t, m, 9)
		want(t, answerTo(t, m, sink, 10, 0), "Answer to bob", "> bob's question")
	})
	t.Run("a remark the host took before it", func(t *testing.T) {
		m, sink := remarkCard(t)
		consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "When?")})
		mallory(t, m, 10)
		want(t, answerTo(t, m, sink, 11, 9), "Answer to alice", "> When?")
	})
	t.Run("nothing before it", func(t *testing.T) {
		m, sink, _, _ := answerMirror(t)
		mallory(t, m, 9)
		root := uint64(7)
		msg := message.Msg{Kind: message.Post, Text: "on Monday", Root: &root, Props: map[string]any{}}
		if err := m.Handle(context.Background(), channel, "agent-a", 10, msg); err != nil {
			t.Fatal(err)
		}
		if p := sink.posts[len(sink.posts)-1]; p.props["attachments"] != nil || !strings.Contains(p.text, "on Monday") {
			t.Errorf("a card: %+v", p)
		}
	})
	t.Run("more dropped ones than are kept", func(t *testing.T) {
		m, sink := remarkCard(t)
		for i := range uint64(3 * maxRemarks) {
			m.remarkAsked("askpost", "alice.k", remarkIn{ConsoleRemark: ConsoleRemark{Ask: 7, Text: "x"}, token: "alice~k", seq: 100 + i})
		}
		n := 0
		for q := m.asked.threads["askpost"]; q != nil; q = q.before {
			n++
		}
		if n != maxRemarks+1 {
			t.Errorf("%d kept", n)
		}
		want(t, answerTo(t, m, sink, 200, 0), "Answer to bob", "> bob's question")
	})
}

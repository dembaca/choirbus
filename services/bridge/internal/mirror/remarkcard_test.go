package mirror

import (
	"context"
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

// answerTo is the card of agent-a's next post in the ask's thread.
func answerTo(t *testing.T, m *Mirror, sink *fakeSink, seq uint64) map[string]any {
	t.Helper()
	root := uint64(7)
	msg := message.Msg{Kind: message.Post, Text: "`ANSWER` · on Monday", Root: &root,
		Props: map[string]any{"a2a.a2a_kind": "ANSWER"}}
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
	wantCard(t, answerTo(t, m, sink, 10), "Answer to alice", "Answer to alice: on Monday", "> When?")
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
			wantCard(t, answerTo(t, m, sink, 10), "Answer to Mallory (`alice.k`)",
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
	c := answerTo(t, m, sink, 10)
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
	wantCard(t, answerTo(t, m, sink, 41), "Answer to alice", "Answer to alice: on Monday", "> the last")
}

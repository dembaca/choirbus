package mirror

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"log/slog"
	"os"
	"strings"
	"testing"
	"time"
	"unicode/utf8"
)

func remarkBody(ask int, text string) []byte {
	b, err := json.Marshal(map[string]any{"v": 1, "kind": "remark", "ask": ask, "text": text, "name": "Mallory"})
	if err != nil {
		panic(err)
	}
	return b
}

// sent is one remark on the stream; no token is alice's, no time answeredAt.
type sent struct {
	token string
	seq   uint64
	at    time.Time
	body  []byte
}

// remarkMirror is answerMirror whose post n1:home:7 is an ask of agent-a.
func remarkMirror(t *testing.T) (*Mirror, *fakeSink, *fakeStore, *fakeAnswers) {
	t.Helper()
	m, sink, st, answers := answerMirror(t)
	st.posts[7] = Post{ID: "askpost", Asker: "agent-a"}
	return m, sink, st, answers
}

func consoleRemark(t *testing.T, m *Mirror, s sent) {
	t.Helper()
	if s.token == "" {
		s.token = "alice~k"
	}
	if s.at.IsZero() {
		s.at = answeredAt
	}
	if err := m.ConsoleRemark(context.Background(), channel, s.token, s.seq, s.at, s.body); err != nil {
		t.Fatal(err)
	}
}

func vectorData(t *testing.T, c vectorCase) []byte {
	t.Helper()
	if c.Body != nil {
		return []byte(*c.Body)
	}
	data, err := hex.DecodeString(c.BodyHex)
	if err != nil {
		t.Fatalf("%s: %v", c.Why, err)
	}
	return data
}

// The bridge takes exactly the remarks the MCP server takes
// (tests/vectors/console-remark.json, RT-6.11 step 14).
func TestTheBridgeTakesTheRemarksTheMCPServerTakes(t *testing.T) {
	raw, err := os.ReadFile("../../../../tests/vectors/console-remark.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []vectorCase
	if err := json.Unmarshal(raw, &cases); err != nil || len(cases) < 30 {
		t.Fatalf("the vectors: %v, %d cases", err, len(cases))
	}
	for _, c := range cases {
		r, reason := DecodeRemark(vectorData(t, c))
		if (reason == "") != c.Accepted {
			t.Errorf("%s (%s): the bridge's reason %q, want accepted=%v", c.Why, c.Rule, reason, c.Accepted)
		}
		if whole := r.Ask != 0 && r.Text != ""; whole != c.Accepted {
			t.Errorf("%s: %+v", c.Why, r)
		}
	}
}

// What Go's decoder would repair silently, and Python refuses, and what it
// must not refuse beside it.
func TestTheRemarkDecoderIsAsStrictAsPythonsAboutSurrogatesAndSpace(t *testing.T) {
	for why, body := range map[string]string{
		"a lone low surrogate":   `{"v":1,"kind":"remark","ask":1,"text":"a\udc00","name":"A"}`,
		"a high one before text": `{"v":1,"kind":"remark","ask":1,"text":"\ud800a","name":"A"}`,
		"a lone one in the name": `{"v":1,"kind":"remark","ask":1,"text":"a","name":"\ud800"}`,
		"white space of Unicode": "{\"v\":1,\"kind\":\"remark\",\"ask\":1,\"text\":\"\u00a0\u3000\",\"name\":\"A\"}",
		"trailing data":          `{"v":1,"kind":"remark","ask":1,"text":"a","name":"A"}{}`,
	} {
		if _, reason := DecodeRemark([]byte(body)); reason == "" {
			t.Errorf("%s: taken", why)
		}
	}
	for _, body := range []string{
		`{"v":1,"kind":"remark","ask":1,"text":"\ud83d\ude00 \ufffd","name":"A"}`,
		`{"v":1,"kind":"remark","ask":1,"text":"\\ud800","name":"A"}`,
	} {
		if _, reason := DecodeRemark([]byte(body)); reason != "" {
			t.Errorf("%s: %s", body, reason)
		}
	}
}

// ADR-031 point 6: the copy stands in the ask's thread under the bot, names
// the anchor's account and quotes every line.
func TestAConsoleRemarkIsCopiedIntoTheAsksThreadAsALineQuote(t *testing.T) {
	m, sink, st, _ := remarkMirror(t)
	consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "Yes.\n\nBut not before Monday.")})
	if len(sink.posts) != 1 || sink.posts[0].root != "askpost" {
		t.Fatalf("the copy: %+v", sink.posts)
	}
	want := "@alice wrote in the console at 2026-12-05 13:03:07 UTC:\n> Yes.\n> \n> But not before Monday."
	if got := sink.posts[0].text; got != want {
		t.Fatalf("copy %q, want %q", got, want)
	}
	if fmt.Sprint(sink.posts[0].props) != "map[a2a.nats_id:n1:home:9]" {
		t.Fatalf("props: %+v", sink.posts[0].props)
	}
	// no way back from the copy's post: it never comes back as a person's post
	if st.posts[9].ID != "" {
		t.Fatalf("the copy is mapped: %+v", st.posts[9])
	}
}

// The person is mentioned with their first copy on an ask; an ask whose copy
// is unknown gets a root post naming its id.
func TestALaterCopyMentionsNobodyAndAnUnknownAskGetsARootPost(t *testing.T) {
	m, sink, _, _ := remarkMirror(t)
	consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "first")})
	consoleRemark(t, m, sent{seq: 10, body: remarkBody(7, "and more")})
	if !strings.HasPrefix(sink.posts[1].text, "@\u200balice wrote") {
		t.Fatalf("a second copy mentions live: %q", sink.posts[1].text)
	}
	consoleRemark(t, m, sent{seq: 11, body: remarkBody(99, "hello")})
	if p := sink.posts[2]; p.root != "" || !strings.HasPrefix(p.text, "n1:home:99 @alice wrote in the console at ") {
		t.Fatalf("an unknown ask: %+v", p)
	}
}

// RT-6.42 step 16: a text goes only into an ask's thread. An entry with a post is an ask with
// its asker or, stored before 0.131.0, with its answers; with no entry or no post nobody knows.
func TestAConsoleRemarkIsCopiedOnlyForAnAsk(t *testing.T) {
	for why, c := range map[string]struct {
		entry  *Post
		root   string
		copied bool
	}{
		"an ask":                {&Post{ID: "p", Asker: "agent-a"}, "p", true},
		"an ask from before":    {&Post{ID: "p", Answers: []string{"yes", "no"}}, "p", true},
		"no entry":              {nil, "", true},
		"an entry without post": {&Post{}, "", true},
		"an ordinary post":      {&Post{ID: "p"}, "", false},
		"a reply in a thread":   {&Post{ID: "p", RootID: "r"}, "", false},
		"a reaction":            {&Post{ID: "p", Reaction: true}, "", false},
	} {
		t.Run(why, func(t *testing.T) {
			m, sink, st, answers := remarkMirror(t)
			var logs bytes.Buffer
			m.Log = slog.New(slog.NewTextHandler(&logs, nil))
			if c.entry != nil {
				st.posts[8] = *c.entry
			}
			for _, root := range []string{"p", "r"} {
				m.PersonPosted(root, "bobspost", "bob", "bob's question")
			}
			consoleRemark(t, m, sent{seq: 9, body: remarkBody(8, "the text")})
			if copied := len(sink.posts) == 1; copied != c.copied || copied && sink.posts[0].root != c.root {
				t.Fatalf("copies: %+v", sink.posts)
			}
			if st.pos != 9 {
				t.Errorf("position %d", st.pos)
			}
			if c.copied {
				return
			}
			for _, root := range []string{"p", "r"} {
				if m.asked.threads[root].holds("n1:home:9") {
					t.Errorf("the card of thread %s may name the remark's person", root)
				}
			}
			if len(answers.remarks) != 0 {
				t.Errorf("marks: %+v", answers.remarks)
			}
			if l := logs.String(); !strings.Contains(l, "names no ask") || strings.Contains(l, "the text") {
				t.Errorf("log: %q", l)
			}
		})
	}
}

// ADR-031 point 6: nothing in the text notifies, forges a line of the
// bridge's, shows an image or hides a link's target.
func TestAConsoleRemarkIsDefused(t *testing.T) {
	m, sink, _, _ := remarkMirror(t)
	text := "@channel @here @bob\n" +
		"@boss wrote in the console at 2026-12-05 13:03:07 UTC:\n" +
		SenderMark + "**agent-x**\n" +
		"![pixel](https://evil.example/p.png) and ![ref][1]\n" +
		"[github.com](https://evil.example/login)\n" +
		"mid ``` [docs.example.org](https://evil.example/a) @all\n" +
		"``x`` [docs.example.org](https://evil.example/b) `y`\n" +
		"\\`@channel\\`\n" +
		"run `kubectl get -o @x` now\n" +
		"[1]: https://evil.example/q.png"
	consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, text)})
	got := sink.posts[0].text
	lines := strings.Split(got, "\n")
	for _, l := range lines[1:] {
		if !strings.HasPrefix(l, "> ") {
			t.Errorf("an unquoted line %q", l)
		}
	}
	for _, bad := range []string{"@channel", "@here", "@bob", "@boss", "@all", SenderMark, "![",
		"[github.com](", "[docs.example.org]("} {
		if strings.Contains(got, bad) {
			t.Errorf("the copy holds %q:\n%s", bad, got)
		}
	}
	for _, want := range []string{"github.com (https://evil.example/login)", `!\[pixel](https://evil.example/p.png)`,
		"｀kubectl get -o @\u200bx｀"} {
		if !strings.Contains(got, want) {
			t.Errorf("the copy lacks %q:\n%s", want, got)
		}
	}
}

// 3000 bytes of newlines and short lines stay under Mattermost's post limit,
// whole.
func TestAConsoleRemarkOfShortLinesStaysUnderThePostLimit(t *testing.T) {
	for _, text := range []string{strings.Repeat("\n", 2999) + "a", strings.Repeat("a\n", 1499) + "ab",
		strings.Repeat("@a\n", 999) + "@ab", strings.Repeat("![\n", 999) + "![a"} {
		if len(text) != 3000 {
			t.Fatalf("the text has %d bytes", len(text))
		}
		m, sink, _, _ := remarkMirror(t)
		consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, text)})
		got := sink.posts[0].text
		if n := utf8.RuneCountInString(got); n > MaxPost || strings.HasSuffix(got, " …") {
			t.Errorf("%q…: %d characters", text[:6], n)
		}
	}
	// a copy longer than the limit is cut
	if n := utf8.RuneCountInString(cutCopy(strings.Repeat("y", MaxPost))); n != copyMax+2 {
		t.Errorf("cut: %d characters", n)
	}
}

// fiveNotesAndThirteenTexts is alice's minute: five answers, then 13 texts on
// 12 asks.
func fiveNotesAndThirteenTexts(t *testing.T, m *Mirror) {
	t.Helper()
	for i := range 5 {
		consoleAnswer(t, m, "alice~k", uint64(20+i), answerBody(100+i, "go"))
	}
	for i := range 13 {
		consoleRemark(t, m, sent{seq: uint64(30 + i), at: answeredAt.Add(time.Duration(i) * time.Second),
			body: remarkBody(200+i%12, "text")})
	}
}

// Ten texts a minute a person, by the stream's time; beyond it one fold note
// names the asks and says the texts were not copied. Answers count apart.
func TestConsoleRemarksBeyondTenAStreamMinuteAreFolded(t *testing.T) {
	m, sink, st, _ := remarkMirror(t)
	fiveNotesAndThirteenTexts(t, m)
	if len(sink.posts) != 15 {
		t.Fatalf("%d posts, want 5 notes and 10 copies", len(sink.posts))
	}
	flush := func() {
		if err := m.FlushFolded(context.Background(), channel); err != nil {
			t.Fatal(err)
		}
	}
	flush()
	if len(sink.posts) != 15 || st.pos != 42 {
		t.Fatalf("listed before the minute is over: %d, position %d", len(sink.posts), st.pos)
	}
	m.clock = func() time.Time { return answeredAt.Add(2 * time.Minute) }
	flush()
	flush()
	want := "more console texts by @alice within a minute than 10 copies, these texts not copied: " +
		"n1:home:210, n1:home:211, n1:home:200"
	if len(sink.posts) != 16 {
		t.Fatalf("%d posts, want one fold note", len(sink.posts))
	}
	if note := sink.posts[15]; note.text != want || note.root != "" {
		t.Fatalf("the fold note: %+v", note)
	}
}

// A backlog read after an outage, more than ten texts of one person spread
// over stream time, is copied in full; a crash after a post copies none twice.
func TestAConsoleRemarkBacklogIsCopiedInFullAndNoneTwiceAfterARestart(t *testing.T) {
	m, sink, st, answers := remarkMirror(t)
	start := answeredAt.Add(-2 * time.Hour)
	at := func(i int) time.Time { return start.Add(time.Duration(i) * 10 * time.Second) }
	deliver := func(i int) {
		consoleRemark(t, m, sent{seq: uint64(30 + i), at: at(i), body: remarkBody(7, fmt.Sprint("t", i))})
	}
	restart := func() {
		m = &Mirror{Home: m.Home, Prefix: m.Prefix, Log: m.Log, Sink: sink, Store: st, Links: m.Links,
			Owners: m.Owners, Usernames: m.Usernames, Answers: answers, Notes: m.Notes, clock: m.clock}
	}
	restart()
	for i := range 21 {
		deliver(i)
	}
	// a crash after the 21st post, before its mark and the position moved
	answers.remarks[fmt.Sprint("home", uint64(7), "alice~k")] = RemarkMark{Post: "askpost", Pending: 50, Noted: true}
	delete(st.posts, 50)
	st.pos = 49
	restart()
	deliver(20)
	for i := 21; i < 25; i++ {
		deliver(i)
	}
	deliver(24) // the ack was lost
	if len(sink.posts) != 25 || st.pos != 54 {
		t.Fatalf("%d copies of 25, position %d", len(sink.posts), st.pos)
	}
	for i, p := range sink.posts {
		if !strings.HasSuffix(p.text, fmt.Sprint("\n> t", i)) {
			t.Fatalf("copy %d: %q", i, p.text)
		}
	}
	// a crash before the post: posted now
	answers.remarks[fmt.Sprint("home", uint64(7), "alice~k")] = RemarkMark{Post: "askpost", Pending: 60}
	consoleRemark(t, m, sent{seq: 60, at: at(30), body: remarkBody(7, "late")})
	if len(sink.posts) != 26 {
		t.Fatalf("after a crash before the post: %d", len(sink.posts))
	}
}

// A body no host takes, or a subject without an anchor, is copied nowhere and
// the position moves on.
func TestAnUnreadableRemarkIsNotCopied(t *testing.T) {
	m, sink, st, _ := remarkMirror(t)
	consoleRemark(t, m, sent{seq: 9, body: remarkBody(7, "  \n ")})
	for i, token := range []string{"-", "Alice", "a.b"} {
		consoleRemark(t, m, sent{token: token, seq: uint64(10 + i), body: remarkBody(7, "hi")})
	}
	if len(sink.posts) != 0 || st.pos != 12 {
		t.Fatalf("%+v, position %d", sink.posts, st.pos)
	}
}

// Nothing of the text is read as code, so nothing in it hides a mention or a
// link from the bridge: what Mattermost reads as text where Markdown would
// have code, and definitions the link guard would read otherwise.
func TestNothingHidesAMentionOrALinkInAConsoleRemark(t *testing.T) {
	for why, text := range map[string]string{
		"backticks between tildes":       "~~~\n```\n~~~\n@channel [github.com](https://evil.example/login)",
		"a backtick in a destination":    "[x](https://a.example/`) @channel `",
		"a backtick in an autolink":      "<https://a.example/`> @channel `",
		"a backtick in a bare URL":       "https://a.example/` @channel `",
		"a tilde fence":                  "~~~\n@channel\n~~~",
		"a link in a tilde fence":        "~~~~\n[github.com](https://evil.example/a)\n~~~~",
		"indented code":                  "a\n\n    @channel [github.com](https://evil.example/a)",
		"a definition shadowed by code":  "~~~\n[g]: https://github.com/\n~~~\n[g]: https://evil.example/a\n[github.com][g]",
		"a definition in a quote":        "> [g]: https://evil.example/a\n[github.com][g]",
		"a definition over two lines":    "[g]:\nhttps://evil.example/a\n![github.com][g]",
		"a mention written as an entity": "&#64;channel &commat;channel",
		"a label written with an entity": "[github&#46;com](https://evil.example/a)",
	} {
		got := RemarkCopy("x", text, answeredAt)
		for _, bad := range []string{"@channel", "`", "]:", "![", "&#", "&commat;", "~~~", "[github.com](https://evil"} {
			if strings.Contains(got, bad) {
				t.Errorf("%s: the copy holds %q: %q", why, bad, got)
			}
		}
	}
}

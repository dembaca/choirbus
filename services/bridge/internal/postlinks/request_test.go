package postlinks

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"os"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

// RT-6.63 step 6: the host's ask about a held foreign request names the held post in the prop
// ask_request. Where the ask's card has exactly that id as code, the copy shows it as a link called
// "the request", never the start of the post.

const theRequest = "[the request](/agents/pl/" + idA + ")"

func inCard(l *Linker, request, text string) string {
	_, card, done := l.Session(context.Background(), home, request)
	defer done()
	return card(text)
}

func TestTheHeldPostsIdAsCodeBecomesALinkCalledTheRequest(t *testing.T) {
	for _, id := range []string{"n1:home:7", idA} {
		l, _ := newLinker()
		got := inCard(l, id, "Held back: post `"+id+"` in home. I do not see its text.")
		if got != "Held back: post "+theRequest+" in home. I do not see its text." {
			t.Errorf("%s: %q", id, got)
		}
		if strings.Contains(got, "merge") {
			t.Errorf("%s: the start of the held post is shown: %q", id, got)
		}
		// a second pass of the linker leaves the link as it is
		if again := rewrite(l, got); again != got {
			t.Errorf("%s: linked again: %q", id, again)
		}
	}
}

func TestOnlyTheRequestsOwnIdAsCodeBecomesTheRequest(t *testing.T) {
	const req = "n1:home:7"
	for name, text := range map[string]string{
		"another id as code":       "`n1:home:70` `n1:home:8` `" + idB + "`",
		"the copy's id as code":    "`" + idA + "`",
		"code that holds more":     "`post n1:home:7` and `n1:home:7 `",
		"a longer code span":       "``n1:home:7``",
		"a span that shows a span": "`` `n1:home:7` ``",
		"a fence":                  "```\n`n1:home:7`\n```",
		"indented code":            "\n    `n1:home:7`\n",
		"an image":                 "!`n1:home:7`",
		"an escaped backtick":      "\\`n1:home:7`",
		"a link's text":            "[see `n1:home:7`](https://chat.example/x)",
		"a word runs into it":      "x`n1:home:7`",
	} {
		l, _ := newLinker()
		if got := inCard(l, req, text); got != text {
			t.Errorf("%s: %q became %q", name, text, got)
		}
	}
	// the id elsewhere, not as code, keeps today's behaviour, and so does the post's own text
	l, _ := newLinker()
	if got := inCard(l, req, "see n1:home:7"); !strings.HasPrefix(got, "see [Go to merge #489") {
		t.Errorf("a bare id in the card: %q", got)
	}
	text, _, done := l.Session(context.Background(), home, req)
	defer done()
	if got := text("post `n1:home:7`"); got != "post `n1:home:7`" {
		t.Errorf("the post's own text: %q", got)
	}
}

func TestARequestThatIsNoPostOfThisHomeStaysCode(t *testing.T) {
	for name, id := range map[string]string{
		"another home's NATS id":      "n1:other:3",
		"a post of another channel":   idB,
		"a post of no served channel": idOut,
		"a direct message":            "n1:@dm:7",
		"no copy":                     "n1:home:8",
		"no post":                     idBot,
		"a deleted post":              id26("deleted"),
		"a system post":               id26("system"),
		"no id: a word":               "see",
		"no id: a line break":         "n1:home:7\n",
		"no id: an id and more":       "n1:home:7:1",
		"no id: a link":               "x](https://evil.example)[",
		"a number past the stream's":  "n1:home:99999999999999999999999",
		"no id: nothing":              "",
	} {
		l, rd := newLinker()
		text := "post `" + id + "` here"
		if got := inCard(l, id, text); got != text {
			t.Errorf("%s: %q", name, got)
		}
		if strings.HasPrefix(name, "no id:") && rd.total() > 0 {
			t.Errorf("%s: looked up", name)
		}
	}
}

func TestARequestNotLookedUpInTimeStaysCode(t *testing.T) {
	const text = "post `n1:home:7`"
	l, rd := newLinker()
	rd.block = true
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, card, done := l.Session(ctx, home, "n1:home:7")
	defer done()
	if got := card(text); got != text {
		t.Errorf("a lookup cut short: %q", got)
	}
	l, _ = newLinker()
	l.pause()
	if got := inCard(l, "n1:home:7", text); got != text {
		t.Errorf("a paused linker: %q", got)
	}
}

// One bound for the whole post: the ten links count the request's too.
func TestTheRequestsLinksCountInThePostsBound(t *testing.T) {
	l, _ := newLinker()
	if got := inCard(l, "n1:home:7", strings.Repeat("`n1:home:7` ", maxLinks+3)); strings.Count(got, theRequest) != maxLinks {
		t.Fatalf("%d links, the bound is %d", strings.Count(got, theRequest), maxLinks)
	}
}

type sentPost struct {
	text  string
	props map[string]any
}

type fakeChat struct {
	mirror.Sink
	mirror.Store
	posts []sentPost
}

func (f *fakeChat) Create(_ context.Context, _, text, _ string, props map[string]any) (string, error) {
	f.posts = append(f.posts, sentPost{text, props})
	return "copy", nil
}
func (f *fakeChat) Post(context.Context, string, uint64) (mirror.Post, bool, error) {
	return mirror.Post{}, false, nil
}
func (f *fakeChat) Position(context.Context, string) (uint64, bool, error)  { return 0, false, nil }
func (f *fakeChat) Save(context.Context, string, uint64, mirror.Post) error { return nil }

// hostAsks is tests/vectors/foreign-ask.json: the asks as the host sends them, which the host's own
// test holds to it.
type hostAsks struct {
	Home, Text string
	Asks       []struct{ Request, Card string }
}

func readHostAsks(t *testing.T) hostAsks {
	t.Helper()
	raw, err := os.ReadFile("../../../../tests/vectors/foreign-ask.json")
	if err != nil {
		t.Fatal(err)
	}
	var vec hostAsks
	if err := json.Unmarshal(raw, &vec); err != nil || len(vec.Asks) != 2 {
		t.Fatalf("%v, %d asks", err, len(vec.Asks))
	}
	return vec
}

// copyOfAsk is what reaches Mattermost of an ask with these props, through the whole mirror with its
// guard: the text and the props as JSON. Both of the vector's held posts are in the home's channel.
func copyOfAsk(t *testing.T, vec hostAsks, props map[string]any) string {
	t.Helper()
	const held = "MARKER of the held post, long enough"
	l, rd := newLinker()
	l.Copies = &fakeCopies{copies: map[string]string{vec.Home + ":7": idA}}
	for _, id := range []string{idA, vec.Asks[1].Request} {
		rd.posts[id] = Post{ID: id, ChannelID: home, Message: held}
	}
	chat := &fakeChat{}
	m := &mirror.Mirror{Home: vec.Home, Prefix: "x_", Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Sink: chat, Store: chat, Links: mirror.LinksNone{}, PostLinks: l}
	err := m.Handle(context.Background(), func(context.Context) (string, error) { return home, nil }, "agent-a", 9,
		message.Msg{Kind: message.Post, Text: vec.Text, Props: props})
	if err != nil || len(chat.posts) != 1 {
		t.Fatalf("%v, %d posts", err, len(chat.posts))
	}
	all, err := json.Marshal(chat.posts[0].props)
	if err != nil {
		t.Fatal(err)
	}
	copied := chat.posts[0].text + string(all)
	if strings.Contains(copied, "MARKER") || strings.Contains(copied, "ask_request") {
		t.Errorf("the held post's text or the prop reached Mattermost: %s", copied)
	}
	return copied
}

// The copy of the host's ask links the request twice and holds nothing of the post's text; the same
// ask without the prop, from a host before it, keeps the id as code.
func TestTheCopyOfAHostsAskLinksTheRequestAndQuotesNothing(t *testing.T) {
	vec := readHostAsks(t)
	for i, target := range []string{idA, vec.Asks[1].Request} {
		ask := vec.Asks[i]
		link, code := "[the request](/agents/pl/"+target+")", "`"+ask.Request+"`"
		props := map[string]any{"x_a2a_kind": "ask", "x_ask_card": ask.Card}
		if got := copyOfAsk(t, vec, props); strings.Count(got, code) != 2 || strings.Contains(got, "the request]") {
			t.Errorf("%s, without the prop: %s", ask.Request, got)
		}
		props["x_ask_request"] = ask.Request
		if got := copyOfAsk(t, vec, props); strings.Count(got, link) != 2 || strings.Contains(got, code) {
			t.Errorf("%s, with the prop: %s", ask.Request, got)
		}
	}
}

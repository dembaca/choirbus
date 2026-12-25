package mirror

import (
	"context"
	"strings"
	"testing"
)

// RT-6.63 step 6: the prop ask_request names the held post of a host's ask, for the linker alone
// (postlinks shows it as "the request"); only on an ask, only a post of this home.

const heldPost = "k3mbd1xq7jfr5e8ytg9wa2zcnh"

func requestGiven(t *testing.T, extra map[string]any) (string, *fakeSink) {
	t.Helper()
	m, sink, _ := askMirror(t)
	links := &fakePostLinks{}
	m.PostLinks = links
	msg := askMsg("🙋 @dembaca", extra)
	if msg.Props["x_a2a_kind"] == "reminder" {
		root := uint64(3)
		msg.Root = &root
	}
	if err := m.Handle(context.Background(), channel, "agent-a", 7, msg); err != nil {
		t.Fatal(err)
	}
	if len(links.requests) != 1 {
		t.Fatalf("%d sessions", len(links.requests))
	}
	for k := range sink.posts[0].props {
		if strings.Contains(k, "ask_request") {
			t.Fatalf("the prop reached Mattermost: %+v", sink.posts[0].props)
		}
	}
	return links.requests[0], sink
}

func TestAnAsksRequestIsGivenToTheLinkerOnlyForThisHomeAndOnlyOnAnAsk(t *testing.T) {
	for _, id := range []string{"n1:home:12", heldPost} {
		if got, _ := requestGiven(t, map[string]any{"x_ask_request": id}); got != id {
			t.Errorf("%s: the linker got %q", id, got)
		}
	}
	for name, props := range map[string]map[string]any{
		"none":              nil,
		"another home":      {"x_ask_request": "n1:other:12"},
		"a home it begins":  {"x_ask_request": "n1:home-2:12"},
		"a direct message":  {"x_ask_request": "n1:@dm:12"},
		"no text":           {"x_ask_request": 12},
		"another prefix":    {"y_ask_request": "n1:home:12"},
		"a reminder":        {"x_ask_request": "n1:home:12", "x_a2a_kind": "reminder"},
		"a post of no kind": {"x_ask_request": "n1:home:12", "x_a2a_kind": "task"},
	} {
		if got, _ := requestGiven(t, props); got != "" {
			t.Errorf("%s: the linker got %q", name, got)
		}
	}
}

// Only the card is shown with it, and a card its link would push past MaxCard keeps the id as code.
func TestTheRequestIsLinkedInTheCardAndNeverCut(t *testing.T) {
	card := func(value string) string {
		return `[{"color":"#e8a317","fallback":"f","title":"Q ` + "`n1:home:12`" + `?","fields":[{"title":"Where","value":"` + value + `","short":false}]}]`
	}
	props := func(value string) map[string]any {
		return map[string]any{"x_ask_request": "n1:home:12", "x_ask_card": card(value)}
	}
	where := func(sink *fakeSink) (string, string) {
		c := sink.posts[0].props["attachments"].([]any)[0].(map[string]any)
		return c["title"].(string), c["fields"].([]any)[0].(map[string]any)["value"].(string)
	}
	_, sink := requestGiven(t, props("post `n1:home:12`"))
	if title, value := where(sink); value != "post [the request](/team/pl/copy)" || title != "Q `n1:home:12`?" {
		t.Fatalf("title %q, value %q", title, value)
	}
	if strings.Contains(sink.posts[0].text, "the request") {
		t.Fatalf("linked in the text: %q", sink.posts[0].text)
	}
	_, sink = requestGiven(t, props(strings.Repeat("x", MaxCard-40)+" `n1:home:12`"))
	if _, value := where(sink); !strings.HasSuffix(value, " `n1:home:12`") {
		t.Fatalf("past MaxCard: %q", value[len(value)-40:])
	}
}

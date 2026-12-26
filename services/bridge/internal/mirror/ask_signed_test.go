package mirror

import (
	"bytes"
	"context"
	"fmt"
	"log/slog"
	"strings"
	"testing"
)

// #1312, #1718: an ask that only a signed answer releases carries the console's link in its copy from
// the start, in the card's Answer field, or as a line where the copy has none. The host says so with
// ask_signed; the bridge writes the link, sets the mark of the note of #1265 (so the link comes once)
// and never lets the prop reach Mattermost.
func signedMirror(t *testing.T) (*Mirror, *fakeSink, *fakeAnswers, *bytes.Buffer) {
	t.Helper()
	m, sink, _ := askMirror(t)
	var logs bytes.Buffer
	m.Log = slog.New(slog.NewTextHandler(&logs, nil))
	answers := &fakeAnswers{m: map[string]Answer{}, folds: map[string]map[string]Fold{}}
	m.Answers = answers
	m.Console = "https://console.example"
	return m, sink, answers, &logs
}

const signLink = "https://console.example/?agent=agent-a&ask=n1%3Ahome%3A7&view=asks"

// noField is the card without its Answer field, as a card of another shape would come.
var noField = strings.Replace(askCardJSON, `"title":"Answer"`, `"title":"Reply"`, 1)

func TestASignedOnlyAskCarriesTheConsoleLinkOnceFromTheStart(t *testing.T) {
	for name, c := range map[string]struct {
		card         string
		line, inCard int
	}{
		"in the Answer field":   {askCardJSON, 0, 1},
		"no Answer field":       {noField, 1, 0},
		"a card not to be read": {"{", 1, 0},
	} {
		m, sink, answers, _ := signedMirror(t)
		msg := askMsg("🙋 @dembaca", map[string]any{"x_ask_signed": "1", "x_ask_card": c.card})
		if err := m.Handle(context.Background(), channel, "agent-a", 7, msg); err != nil {
			t.Fatal(err)
		}
		text, props := sink.posts[0].text, sink.posts[0].props
		if n := strings.Count(text, signLink); n != c.line || strings.Contains(text, "needs your signature") != (c.line == 1) {
			t.Errorf("%s: %d links in the text, want %d: %q", name, n, c.line, text)
		}
		if n := strings.Count(fmt.Sprint(props["attachments"]), signLink); n != c.inCard {
			t.Errorf("%s: %d links in the card, want %d: %+v", name, n, c.inCard, props)
		}
		if _, ok := props["x_ask_signed"]; ok {
			t.Errorf("%s: ask_signed reached Mattermost: %+v", name, props)
		}
		if a, _, _ := answers.Answer(context.Background(), "home", 7, HintMark); !a.Noted {
			t.Errorf("%s: the mark of the note of #1265 is not set: the link would come twice", name)
		}
	}
}

func TestAnAskWithoutTheWordOrOnlyAReminderGetsNoLine(t *testing.T) {
	m, sink, answers, _ := signedMirror(t)
	ctx := context.Background()
	if err := m.Handle(ctx, channel, "agent-a", 7, askMsg("🙋 @dembaca", nil)); err != nil {
		t.Fatal(err)
	}
	other := askMsg("🙋 @dembaca", map[string]any{"x_ask_signed": "yes"})
	if err := m.Handle(ctx, channel, "agent-a", 8, other); err != nil {
		t.Fatal(err)
	}
	root := uint64(7)
	rem := askMsg("🙋 @dembaca", map[string]any{"x_ask_signed": "1", "x_a2a_kind": "reminder"})
	rem.Root = &root
	if err := m.Handle(ctx, channel, "agent-a", 9, rem); err != nil {
		t.Fatal(err)
	}
	for i, p := range sink.posts {
		if strings.Contains(p.text, "signature") {
			t.Fatalf("post %d has a line: %q", i, p.text)
		}
	}
	if a, _, _ := answers.Answer(ctx, "home", 7, HintMark); a.Noted {
		t.Fatal("a mark was set without a line")
	}
}

func TestWithoutAConsoleAddressNoLineAndOneLogLine(t *testing.T) {
	m, sink, _, logs := signedMirror(t)
	m.Console = ""
	for seq := uint64(7); seq <= 8; seq++ {
		msg := askMsg("🙋 @dembaca", map[string]any{"x_ask_signed": "1"})
		if err := m.Handle(context.Background(), channel, "agent-a", seq, msg); err != nil {
			t.Fatal(err)
		}
	}
	if strings.Contains(sink.posts[0].text, "signature") || strings.Contains(sink.posts[1].text, "signature") {
		t.Fatalf("a line without a console: %q", sink.posts[0].text)
	}
	if n := strings.Count(logs.String(), "CB_BRIDGE_CONSOLE_URL"); n != 1 {
		t.Fatalf("%d log lines, want one: %q", n, logs.String())
	}
}

// A 👎 refuses without a signature only on go / no-go or no answers (ADR-021 point 4): an ask
// with other answers, open while its host got pinned, must not be told so.
func TestTheRefusalWithoutASignatureIsSaidOnlyWhereItHolds(t *testing.T) {
	for answers, want := range map[any]bool{
		`["go","no-go"]`: true, `["Go"," NO-GO "]`: true, nil: true,
		`["merge now","wait"]`: false, `["go","no-go","later"]`: false, `not json`: false,
	} {
		m, sink, _, _ := signedMirror(t)
		msg := askMsg("🙋 @dembaca", map[string]any{"x_ask_signed": "1", "x_ask_answers": answers, "x_ask_card": noField})
		if answers == nil {
			delete(msg.Props, "x_ask_answers")
		}
		if err := m.Handle(context.Background(), channel, "agent-a", 7, msg); err != nil {
			t.Fatal(err)
		}
		text := sink.posts[0].text
		if !strings.Contains(text, "needs your signature") || strings.Contains(text, "refuses without one") != want {
			t.Fatalf("answers %v: %q", answers, text)
		}
	}
}

// answerValue is the Answer field of the copy's card.
func answerValue(t *testing.T, sink *fakeSink) any {
	t.Helper()
	cards, _ := sink.posts[0].props["attachments"].([]any)
	if len(cards) != 1 {
		t.Fatalf("no card: %+v", sink.posts[0].props)
	}
	return cards[0].(map[string]any)["fields"].([]any)[2].(map[string]any)["value"]
}

func signedCopyAnswer(t *testing.T, console string, extra map[string]any) any {
	t.Helper()
	m, sink, _, _ := signedMirror(t)
	m.Console = console
	msg := askMsg("🙋 @dembaca", map[string]any{"x_ask_signed": "1"})
	for k, v := range extra {
		msg.Props[k] = v
	}
	if err := m.Handle(context.Background(), channel, "agent-a", 7, msg); err != nil {
		t.Fatal(err)
	}
	if msg.Props["x_ask_card"] != askCardJSON {
		t.Fatalf("the ask's own card changed: %v", msg.Props["x_ask_card"])
	}
	return answerValue(t, sink)
}

func TestASignedOnlyAsksCardOffersOnlyTheRefusalAndTheConsole(t *testing.T) {
	got := signedCopyAnswer(t, "https://console.example", nil)
	if want := "👎 = no-go · yes: [sign on the console](https://console.example/?agent=agent-a&ask=n1%3Ahome%3A7&view=asks)"; got != want {
		t.Fatalf("Answer %q, want %q", got, want)
	}
}

func TestASignedOnlyAskWithOwnAnswersPointsOnlyToTheConsole(t *testing.T) {
	got := signedCopyAnswer(t, "https://console.example", map[string]any{"x_ask_answers": `["merge now","wait"]`})
	if want := "[sign on the console](https://console.example/?agent=agent-a&ask=n1%3Ahome%3A7&view=asks)"; got != want {
		t.Fatalf("Answer %q, want %q", got, want)
	}
}

func TestWithoutAConsoleAddressTheCardStaysAsItIs(t *testing.T) {
	got := signedCopyAnswer(t, "", nil)
	if want := "👍 = go · 👎 = no-go · or reply in this thread"; got != want {
		t.Fatalf("Answer %q, want %q", got, want)
	}
}

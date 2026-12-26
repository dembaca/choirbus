package mirror

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"testing"
)

// reactingMirror is answerMirror whose entry n1:home:7 is an ask with those
// answers of its own.
func reactingMirror(t *testing.T, answers ...string) (*Mirror, *fakeSink, *fakeStore, *fakeAnswers) {
	m, sink, st, kept := answerMirror(t)
	st.posts[7] = Post{ID: "askpost", Asker: "agent-a", Answers: answers}
	return m, sink, st, kept
}

func wantReactions(t *testing.T, sink *fakeSink, set, removed []string) {
	t.Helper()
	if !slices.Equal(sink.reacted, set) || !slices.Equal(sink.unreacted, removed) {
		t.Fatalf("set %v, want %v; removed %v, want %v", sink.reacted, set, sink.unreacted, removed)
	}
}

// RT-6.42 step 14 (#1620): the answer goes on the ask at once, once; a changed
// one takes the place of the old; never the ✅.
func TestAConsoleAnswerIsShownOnItsAsk(t *testing.T) {
	m, sink, _, _ := reactingMirror(t)
	consoleAnswer(t, m, "alice~k", 9, answerBody(7, "go"))
	wantReactions(t, sink, []string{"askpost/+1"}, nil)
	consoleAnswer(t, m, "alice~k", 10, answerBody(7, "go")) // the console's resend
	consoleAnswer(t, m, "alice~k", 10, answerBody(7, "go")) // redelivered after a restart
	wantReactions(t, sink, []string{"askpost/+1"}, nil)
	consoleAnswer(t, m, "alice~k", 11, answerBody(7, "no"))
	wantReactions(t, sink, []string{"askpost/+1", "askpost/-1"}, []string{"askpost/+1"})
}

func TestTheShownReactionFollowsTheAsksAnswers(t *testing.T) {
	for _, c := range []struct {
		choice  string
		answers int
		want    string
	}{
		{"go", 0, "+1"}, {"no", 0, "-1"}, {"go", 2, "+1"}, {"no", 2, "-1"},
		{"A", 3, "one"}, {"B", 3, "two"}, {"C", 3, "three"}, {"D", 4, "four"},
		{"D", 3, ""}, {"A", 2, ""}, {"A", 0, ""}, {"go", 3, ""}, {"", 2, ""},
	} {
		if got := reactionFor(c.choice, c.answers); got != c.want {
			t.Errorf("reactionFor(%q, %d) = %q, want %q", c.choice, c.answers, got, c.want)
		}
	}
	m, sink, _, _ := reactingMirror(t, "red", "green", "blue")
	consoleAnswer(t, m, "alice~k", 9, answerBody(7, "B"))
	wantReactions(t, sink, []string{"askpost/two"}, nil)
}

// Only an ask's own post: a post that is no ask, one unknown, a refused body and
// a token that names no person get nothing.
func TestOnlyAnAskGetsTheAnswerShown(t *testing.T) {
	m, sink, st, _ := reactingMirror(t)
	st.posts[8] = Post{ID: "plainpost"}
	consoleAnswer(t, m, "alice~k", 9, answerBody(8, "go"))
	consoleAnswer(t, m, "alice~k", 10, answerBody(99, "go"))
	consoleAnswer(t, m, "alice~k", 11, []byte(`{"v":1,"kind":"answer","ask":7}`))
	consoleAnswer(t, m, "-", 12, answerBody(7, "go"))
	wantReactions(t, sink, nil, nil)
}

// The bot holds one reaction per emoji: it stays while anyone it stands for
// does, another person's answer or an agent's reaction without a bot of its own.
func TestTheShownReactionIsSharedByCount(t *testing.T) {
	m, sink, _, _ := reactingMirror(t)
	if err := m.countedReact(context.Background(), "agent-b", SeqRef(7), "askpost", "+1"); err != nil {
		t.Fatal(err)
	}
	consoleAnswer(t, m, "alice~k", 9, answerBody(7, "go"))
	consoleAnswer(t, m, "bob~k", 10, answerBody(7, "go"))
	consoleAnswer(t, m, "alice~k", 11, answerBody(7, "no"))
	consoleAnswer(t, m, "bob~k", 12, answerBody(7, "no"))
	wantReactions(t, sink, []string{"askpost/+1", "askpost/-1"}, nil) // agent-b's 👍 stays
}

// failingReactions is a Sink whose reactions fail while err is set, posts not.
type failingReactions struct {
	*fakeSink
	err error
}

func (f *failingReactions) React(ctx context.Context, post, emoji string) error {
	if f.err != nil {
		return f.err
	}
	return f.fakeSink.React(ctx, post, emoji)
}

func (f *failingReactions) Unreact(ctx context.Context, post, emoji string) error {
	if f.err != nil {
		return f.err
	}
	return f.fakeSink.Unreact(ctx, post, emoji)
}

// A reaction that fails holds back neither the note nor the position, and the
// same answer sent again tries once more; a removal that fails leaves the old
// reaction recorded, and no second one beside it.
func TestAFailedReactionNeverHoldsTheNoteBack(t *testing.T) {
	m, sink, st, kept := reactingMirror(t)
	flaky := &failingReactions{fakeSink: sink, err: errors.New("502")}
	m.Sink = flaky
	consoleAnswer(t, m, "alice~k", 9, answerBody(7, "go"))
	state := func() string {
		return fmt.Sprintf("%d notes, position %d, shown %q", len(sink.posts), st.pos, kept.m["home7alice~k"].Reaction)
	}
	if got, want := state(), `1 notes, position 9, shown ""`; got != want {
		t.Fatalf("%s, want %s", got, want)
	}
	flaky.err = nil
	consoleAnswer(t, m, "alice~k", 10, answerBody(7, "go"))
	wantReactions(t, sink, []string{"askpost/+1"}, nil)
	flaky.err = errors.New("502")
	consoleAnswer(t, m, "alice~k", 11, answerBody(7, "no"))
	if got, want := state(), `2 notes, position 11, shown "+1"`; got != want {
		t.Fatalf("%s, want %s", got, want)
	}
	flaky.err = nil
	consoleAnswer(t, m, "alice~k", 12, answerBody(7, "no"))
	wantReactions(t, sink, []string{"askpost/+1", "askpost/-1"}, []string{"askpost/+1"})
}

// Another answer of the person in the chat takes the console's reaction away;
// the same one there, and its removal, leave it.
func TestAChangedAnswerInTheChatTakesTheShownReactionAway(t *testing.T) {
	m, sink, _, _ := reactingMirror(t)
	chat := func(choice string, added bool) {
		t.Helper()
		if err := m.ChatAnswer(context.Background(), "alice~k", 7, "askpost", choice, added); err != nil {
			t.Fatal(err)
		}
	}
	consoleAnswer(t, m, "alice~k", 9, answerBody(7, "go"))
	chat("go", true)
	chat("go", false)
	wantReactions(t, sink, []string{"askpost/+1"}, nil)
	chat("no", true)
	wantReactions(t, sink, []string{"askpost/+1"}, []string{"askpost/+1"})
	consoleAnswer(t, m, "alice~k", 10, answerBody(7, "go"))
	wantReactions(t, sink, []string{"askpost/+1", "askpost/+1"}, []string{"askpost/+1"})
}

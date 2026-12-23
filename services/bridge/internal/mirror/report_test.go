package mirror

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

var updateBridgeRecords = flag.Bool("update-bridge-records", false, "rewrite mcp/tests/testdata/bridge_records/*.json")

type published struct {
	subject string
	raw     []byte
}

type fakePublisher struct {
	got []published
	err error
}

func (f *fakePublisher) Publish(subject string, data []byte) error {
	if f.err != nil {
		return f.err
	}
	f.got = append(f.got, published{subject: subject, raw: data})
	return nil
}

const reportSubject = "bus.relay.dm.agent-a.botbotbotbotbotbotbotbotbo"

func reporting(m *Mirror) *fakePublisher {
	pub := &fakePublisher{}
	m.Reports = &Reports{Publisher: pub, BusPrefix: "bus", BotID: "botbotbotbotbotbotbotbotbo"}
	return pub
}

// sent is what was published, one "subject body" line each.
func (f *fakePublisher) sent() []string {
	var out []string
	for _, p := range f.got {
		out = append(out, p.subject+" "+string(p.raw))
	}
	return out
}

func body(seq int, what, why, rest string) string {
	return fmt.Sprintf(`%s {"v":2,"kind":"mirror_refused","home":"home","seq":%d,"what":%q,"why":%q%s}`,
		reportSubject, seq, what, why, rest)
}

// RT-6.47 step 13 (#1354): a reply or reaction naming a post that fails the check is
// reported to the agent that wrote it, the subject's last token, once; a replay of the
// same sequence reports nothing more.
func TestAPostThatFailsTheTargetCheckIsReportedOnce(t *testing.T) {
	reaction := `,"emoji":"eyes","target":"` + otherAsk + `"`
	cases := map[string]struct {
		msg  message.Msg
		want string
	}{
		"reply": {message.Msg{Kind: message.Post, Text: "agent-b", MMRoot: otherAsk},
			body(7, "post", CodeTargetBot, "")},
		"reaction": {message.Msg{Kind: message.Reaction, Emoji: "eyes", MMRef: otherAsk},
			body(7, "reaction", CodeTargetBot, reaction)},
		"removal": {message.Msg{Kind: message.Unreaction, Emoji: "eyes", MMRef: otherAsk},
			body(7, "reaction", CodeTargetBot, reaction)},
	}
	for name, c := range cases {
		m, _, _, _, _ := targetMirror(t)
		pub := reporting(m)
		for range 2 {
			if err := m.Handle(context.Background(), channel, "agent-a", 7, c.msg); err != nil {
				t.Fatal(name, err)
			}
		}
		if got := pub.sent(); !slices.Equal(got, []string{c.want}) {
			t.Fatalf("%s: %q", name, got)
		}
	}
}

// handleAll mirrors the messages from sequence first on.
func handleAll(t *testing.T, m *Mirror, first uint64, msgs ...message.Msg) {
	t.Helper()
	for i, msg := range msgs {
		if err := m.Handle(context.Background(), channel, "agent-a", first+uint64(i), msg); err != nil {
			t.Fatal(err)
		}
	}
}

// A reaction on a copy that is gone (404) is reported; removing one is not, and a
// failed publish does not stop the home.
func TestAReactionOnAGoneCopyIsReportedAndAFailedReportStallsNothing(t *testing.T) {
	m, sink, st := newMirror(t)
	pub := reporting(m)
	st.posts[1] = Post{ID: "mm1"}
	sink.err = &Refused{Status: 404, Err: errors.New("gone")}
	ref := uint64(1)
	react := message.Msg{Kind: message.Reaction, Emoji: "eyes", Ref: &ref}
	unreact := react
	unreact.Kind = message.Unreaction
	handleAll(t, m, 2, react, unreact)
	want := body(2, "reaction", CodeNotFound, `,"emoji":"eyes","target":"n1:home:1"`)
	if got := pub.sent(); !slices.Equal(got, []string{want}) {
		t.Fatalf("%q", got)
	}
	pub.err = errors.New("no connection")
	handleAll(t, m, 4, react)
	if st.pos != 4 {
		t.Fatal(st.pos)
	}
}

// The record the host reads (mcp/tests/test_mirror_report.py and the older hosts' rows).
func TestTheReportIsTheFixtureTheHostReads(t *testing.T) {
	m, _, _ := newMirror(t)
	pub := reporting(m)
	ref := uint64(3)
	m.ReportRefused("agent-a", 9, message.Msg{Kind: message.Reaction, Emoji: "eyes", Ref: &ref}, 413)
	path := filepath.Join("..", "..", "..", "..", "mcp", "tests", "testdata", "bridge_records", "mirror_refused.json")
	got := append(pub.got[0].raw, '\n')
	if *updateBridgeRecords {
		if err := os.WriteFile(path, got, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	want, err := os.ReadFile(path)
	if err != nil || string(want) != string(got) {
		t.Fatalf("the fixture differs (go test -run Fixture -update-bridge-records): %s, %v", got, err)
	}
}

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

func body(seq int, why string) string {
	return fmt.Sprintf(`%s {"v":2,"kind":"mirror_refused","home":"home","seq":%d,"why":%q}`,
		reportSubject, seq, why)
}

// RT-6.47 step 13 (#1354): a reply naming a post that fails the check is reported to
// the agent that wrote it, the subject's last token, once; a replay of the same
// sequence reports nothing more.
func TestAPostThatFailsTheTargetCheckIsReportedOnce(t *testing.T) {
	m, _, _, _, _ := targetMirror(t)
	pub := reporting(m)
	reply := message.Msg{Kind: message.Post, Text: "agent-b", MMRoot: otherAsk}
	for range 2 {
		if err := m.Handle(context.Background(), channel, "agent-a", 7, reply); err != nil {
			t.Fatal(err)
		}
	}
	if got := pub.sent(); !slices.Equal(got, []string{body(7, CodeTargetBot)}) {
		t.Fatalf("%q", got)
	}
}

// failingSave is a store whose Save fails.
type failingSave struct{ Store }

func (failingSave) Save(context.Context, string, uint64, Post) error {
	return errors.New("no bucket")
}

// The report follows the saved position: with the save failed nothing is reported yet,
// or the message's redelivery would report it twice.
func TestAPostIsReportedOnlyAfterItsPositionIsSaved(t *testing.T) {
	m, _, st, _, _ := targetMirror(t)
	pub := reporting(m)
	m.Store = failingSave{st}
	reply := message.Msg{Kind: message.Post, Text: "agent-b", MMRoot: otherAsk}
	if err := m.Handle(context.Background(), channel, "agent-a", 7, reply); err == nil {
		t.Fatal("the failed save was swallowed")
	}
	if got := pub.sent(); len(got) != 0 {
		t.Fatalf("reported before the position was saved: %q", got)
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

// A refused reaction is the log's alone: a failed check, a removal and a copy that is
// gone report nothing.
func TestARefusedReactionIsNotReported(t *testing.T) {
	m, _, _, _, _ := targetMirror(t)
	pub := reporting(m)
	named := message.Msg{Kind: message.Reaction, Emoji: "eyes", MMRef: otherAsk}
	removal := named
	removal.Kind = message.Unreaction
	handleAll(t, m, 7, named, removal)
	gone, sink, st := newMirror(t)
	gone.Reports = m.Reports
	st.posts[1] = Post{ID: "mm1"}
	sink.err = &Refused{Status: 404, Err: errors.New("gone")}
	ref := uint64(1)
	handleAll(t, gone, 2, message.Msg{Kind: message.Reaction, Emoji: "eyes", Ref: &ref})
	gone.ReportRefused("agent-a", 3, named, 404) // the reader's way
	if got := pub.sent(); len(got) != 0 {
		t.Fatalf("%q", got)
	}
}

// A failed publish does not stop the home.
func TestAFailedReportStallsNothing(t *testing.T) {
	m, _, st, _, _ := targetMirror(t)
	reporting(m).err = errors.New("no connection")
	handleAll(t, m, 7, message.Msg{Kind: message.Post, Text: "agent-b", MMRoot: otherAsk})
	if st.pos != 7 {
		t.Fatal(st.pos)
	}
}

// The record the host reads (mcp/tests/test_mirror_report.py and the older hosts' rows).
func TestTheReportIsTheFixtureTheHostReads(t *testing.T) {
	m, _, _ := newMirror(t)
	pub := reporting(m)
	m.ReportRefused("agent-a", 9, message.Msg{Kind: message.Post, Text: "long"}, 413)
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

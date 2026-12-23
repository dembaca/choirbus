package mirror

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"os"
	"path/filepath"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

var updateBridgeRecords = flag.Bool("update-bridge-records", false, "rewrite mcp/tests/testdata/bridge_records/*.json")

type published struct {
	subject string
	body    map[string]any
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
	p := published{subject: subject, raw: data}
	if err := json.Unmarshal(data, &p.body); err != nil {
		return err
	}
	f.got = append(f.got, p)
	return nil
}

const reportSubject = "bus.relay.dm.agent-a.botbotbotbotbotbotbotbotbo"

func reporting(m *Mirror) *fakePublisher {
	pub := &fakePublisher{}
	m.Reports = &Reports{Publisher: pub, BusPrefix: "bus", BotID: "botbotbotbotbotbotbotbotbo"}
	return pub
}

// RT-6.47 step 13 (#1354): a reply or reaction naming a post that fails the check is
// reported to the agent that wrote it, the subject's last token, once; a replay of the
// same sequence reports nothing more.
func TestAPostThatFailsTheTargetCheckIsReportedOnce(t *testing.T) {
	cases := []struct {
		name         string
		msg          message.Msg
		what, target string
	}{
		{"reply", message.Msg{Kind: message.Post, Text: "agent-b", MMRoot: otherAsk}, "post", ""},
		{"reaction", message.Msg{Kind: message.Reaction, Emoji: "eyes", MMRef: otherAsk}, "reaction", otherAsk},
		{"removal", message.Msg{Kind: message.Unreaction, Emoji: "eyes", MMRef: otherAsk}, "reaction", otherAsk},
	}
	for _, c := range cases {
		m, _, _, _, _ := targetMirror(t)
		pub := reporting(m)
		for range 2 {
			if err := m.Handle(context.Background(), channel, "agent-a", 7, c.msg); err != nil {
				t.Fatal(c.name, err)
			}
		}
		if len(pub.got) != 1 || pub.got[0].subject != reportSubject {
			t.Fatalf("%s: %+v", c.name, pub.got)
		}
		b := pub.got[0].body
		target, _ := b["target"].(string)
		if b["v"] != float64(2) || b["kind"] != "mirror_refused" || b["home"] != "home" || b["seq"] != float64(7) ||
			b["what"] != c.what || b["why"] != CodeTargetBot || target != c.target {
			t.Fatalf("%s: %+v", c.name, b)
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
	if err := m.Handle(context.Background(), channel, "agent-a", 2, react); err != nil {
		t.Fatal(err)
	}
	react.Kind = message.Unreaction
	if err := m.Handle(context.Background(), channel, "agent-a", 3, react); err != nil {
		t.Fatal(err)
	}
	if len(pub.got) != 1 || pub.got[0].body["why"] != CodeNotFound || pub.got[0].body["target"] != "n1:home:1" {
		t.Fatalf("%+v", pub.got)
	}
	pub.err = errors.New("no connection")
	react.Kind = message.Reaction
	if err := m.Handle(context.Background(), channel, "agent-a", 4, react); err != nil || st.pos != 4 {
		t.Fatal(err, st.pos)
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

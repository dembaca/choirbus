package mirror

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"strings"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/message"
)

// RT-6.42 step 13: an agent's reply in a person's Mattermost
// thread and its reaction on a Mattermost post, named by the post's id, are
// written only after the bridge read the post and found it in the home.

const (
	personPost = "qqqqqqqqqqqqqqqqqqqqqqqqqq"
	personNote = "rrrrrrrrrrrrrrrrrrrrrrrrrr" // a person's reply in that thread
	oldAsk     = "oooooooooooooooooooooooooo" // agent-a's ask from before the switch
	otherAsk   = "bbbbbbbbbbbbbbbbbbbbbbbbbb" // agent-b's ask from before the switch
	otherNote  = "nnnnnnnnnnnnnnnnnnnnnnnnnn" // a person's reply in agent-b's ask thread
)

type fakeTargets struct {
	posts map[string]Target
	read  []string
	err   error
	errOn string // only this post's read fails with err, when set
}

func (f *fakeTargets) Target(_ context.Context, id string) (Target, error) {
	f.read = append(f.read, id)
	if f.err != nil && (f.errOn == "" || f.errOn == id) {
		return Target{}, f.err
	}
	t, ok := f.posts[id]
	if !ok {
		return Target{}, statusErr(404)
	}
	return t, nil
}

type linksOf map[string]string

func (l linksOf) ShownAs(_ context.Context, agent string) (string, error) { return l[agent], nil }

func targetMirror(t *testing.T) (*Mirror, *fakeSink, *fakeStore, *fakeTargets, *bytes.Buffer) {
	t.Helper()
	m, sink, st := newMirror(t)
	var logs bytes.Buffer
	m.Log = slog.New(slog.NewTextHandler(&logs, nil))
	m.Prefix = "x_"
	m.Links = linksOf{"agent-a": "agent-a-bot"}
	tg := &fakeTargets{posts: map[string]Target{
		personPost: {ID: personPost, ChannelID: "chan", AuthorName: "dembaca"},
		personNote: {ID: personNote, ChannelID: "chan", RootID: personPost, AuthorName: "dembaca"},
		oldAsk:     {ID: oldAsk, ChannelID: "chan", AuthorName: "agent-a-bot", AuthorBot: true},
		otherAsk:   {ID: otherAsk, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true},
		otherNote:  {ID: otherNote, ChannelID: "chan", RootID: otherAsk, AuthorName: "dembaca"},
	}}
	m.Targets = tg
	return m, sink, st, tg, &logs
}

func reply(root, text string) message.Msg {
	return message.Msg{Kind: message.Post, Text: text, MMRoot: root, Props: map[string]any{}}
}

func react(kind message.Kind, post string) message.Msg {
	return message.Msg{Kind: kind, Emoji: "eyes", MMRef: post, Props: map[string]any{}}
}

func TestAReplyGoesIntoThePersonsThreadWithEveryMentionPlain(t *testing.T) {
	m, sink, st, _, _ := targetMirror(t)
	ctx := context.Background()
	if err := m.Handle(ctx, channel, "agent-a", 5, reply(personPost, "on it @dembaca @channel")); err != nil {
		t.Fatal(err)
	}
	// a reply to a person's reply joins the thread's root
	if err := m.Handle(ctx, channel, "agent-a", 6, reply(personNote, "done")); err != nil {
		t.Fatal(err)
	}
	if len(sink.posts) != 2 || sink.posts[0].root != personPost || sink.posts[1].root != personPost {
		t.Fatalf("%+v", sink.posts)
	}
	if strings.Contains(sink.posts[0].text, "@dembaca") || strings.Contains(sink.posts[0].text, "@channel") {
		t.Fatalf("a mention survived: %q", sink.posts[0].text)
	}
	if sink.posts[0].props["x_nats_id"] != "n1:home:5" {
		t.Fatalf("props: %+v", sink.posts[0].props)
	}
	if p := st.posts[5]; p.RootID != personPost {
		t.Fatalf("the map: %+v", p)
	}
}

func TestAReactionAndItsRemovalLandOnThePost(t *testing.T) {
	m, sink, st, _, _ := targetMirror(t)
	ctx := context.Background()
	if err := m.Handle(ctx, channel, "agent-a", 5, react(message.Reaction, personPost)); err != nil {
		t.Fatal(err)
	}
	if err := m.Handle(ctx, channel, "agent-a", 6, react(message.Unreaction, personPost)); err != nil {
		t.Fatal(err)
	}
	if len(sink.reacted) != 1 || sink.reacted[0] != personPost+"/eyes" ||
		len(sink.unreacted) != 1 || sink.unreacted[0] != personPost+"/eyes" {
		t.Fatalf("reacted %v unreacted %v", sink.reacted, sink.unreacted)
	}
	// no way back from the person's post to the reaction's sequence
	if p, ok := st.posts[5]; !ok || p.ID != "" {
		t.Fatalf("the map: %+v %v", p, ok)
	}
}

func TestTheSendersOwnAskFromBeforeTheSwitchTakesItsCheckMarkAndNote(t *testing.T) {
	m, sink, _, _, _ := targetMirror(t)
	ctx := context.Background()
	if err := m.Handle(ctx, channel, "agent-a", 5, react(message.Reaction, oldAsk)); err != nil {
		t.Fatal(err)
	}
	if err := m.Handle(ctx, channel, "agent-a", 6, reply(oldAsk, "merged")); err != nil {
		t.Fatal(err)
	}
	if len(sink.reacted) != 1 || len(sink.posts) != 1 || sink.posts[0].root != oldAsk {
		t.Fatalf("reacted %v posts %+v", sink.reacted, sink.posts)
	}
}

// Fail closed: nothing is written for a post of another channel, a deleted,
// system or webhook post, another bot's post, an unknown or unreadable one,
// and nothing at all.
func TestAMattermostPostThatFailsTheCheckGetsNothing(t *testing.T) {
	ctx := context.Background()
	for name, tc := range map[string]struct {
		sender string
		target Target
	}{
		"other channel":   {"agent-a", Target{ID: personPost, ChannelID: "elsewhere"}},
		"deleted":         {"agent-a", Target{ID: personPost, ChannelID: "chan", DeleteAt: 1}},
		"system post":     {"agent-a", Target{ID: personPost, ChannelID: "chan", Type: "system_join_channel"}},
		"webhook":         {"agent-a", Target{ID: personPost, ChannelID: "chan", Webhook: true}},
		"another's bot":   {"agent-a", Target{ID: personPost, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true}},
		"unlinked sender": {"agent-z", Target{ID: personPost, ChannelID: "chan", AuthorName: "", AuthorBot: true}},
		"another post":    {"agent-a", Target{ID: personNote, ChannelID: "chan"}},
		"unknown":         {"agent-a", Target{}},
	} {
		m, sink, st, tg, logs := targetMirror(t)
		tg.posts = map[string]Target{}
		if tc.target.ID != "" {
			tg.posts[personPost] = tc.target
		}
		if err := m.Handle(ctx, channel, tc.sender, 5, reply(personPost, "hi")); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if err := m.Handle(ctx, channel, tc.sender, 6, react(message.Reaction, personPost)); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if len(sink.posts) != 0 || len(sink.reacted) != 0 {
			t.Errorf("%s: written: %+v %v", name, sink.posts, sink.reacted)
		}
		if st.pos != 6 || !strings.Contains(logs.String(), "naming a Mattermost post is not written") {
			t.Errorf("%s: position %d, log %q", name, st.pos, logs.String())
		}
	}
}

func TestAPostReadThatMayPassIsTriedAgain(t *testing.T) {
	for _, err := range []error{errors.New("connection refused"), statusErr(502), statusErr(429)} {
		m, sink, st, tg, _ := targetMirror(t)
		tg.err = err
		if got := m.Handle(context.Background(), channel, "agent-a", 5, reply(personPost, "hi")); got == nil {
			t.Fatalf("%v: no error, so the reader moves on", err)
		}
		if len(sink.posts) != 0 || st.pos != 0 {
			t.Fatalf("%v: written or moved on", err)
		}
	}
	m, _, st, tg, _ := targetMirror(t)
	tg.err = statusErr(403) // the bridge bot cannot read it: not in its channel
	if err := m.Handle(context.Background(), channel, "agent-a", 5, reply(personPost, "hi")); err != nil || st.pos != 5 {
		t.Fatalf("a refusal skips: %v %d", err, st.pos)
	}
}

// A reminder of an earlier ask keeps its one mention by the asks' rule
// (ask.go); any other reply names nobody.
func TestAReminderInAMattermostThreadKeepsTheAsksMention(t *testing.T) {
	m, sink, _, _, _ := targetMirror(t)
	m.People = &fakePeople{people: map[string]bool{"dembaca": true}}
	m.Directory = fakeDirectory{"id-dembaca": "dembaca"}
	ctx := context.Background()
	rem := reply(oldAsk, "@dembaca still waiting")
	rem.Props = map[string]any{"x_a2a_kind": "reminder", "x_ask_to": "dembaca"}
	if err := m.Handle(ctx, channel, "agent-a", 5, rem); err != nil {
		t.Fatal(err)
	}
	plain := reply(oldAsk, "@dembaca thanks")
	plain.Props = map[string]any{"x_ask_to": "dembaca"}
	if err := m.Handle(ctx, channel, "agent-a", 6, plain); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(sink.posts[0].text, "@dembaca still") || strings.Contains(sink.posts[1].text, "@dembaca") {
		t.Fatalf("%q / %q", sink.posts[0].text, sink.posts[1].text)
	}
	if _, ok := sink.posts[0].props["x_ask_to"]; ok {
		t.Fatalf("ask_to reached Mattermost: %+v", sink.posts[0].props)
	}
}

// The thread a reply joins passes the check too: a person's reply in another
// agent's ask thread is a person's post, but its root is another bot's, so
// nothing is written there; a reaction on that reply is the person's post's
// own and goes on.
func TestAReplyToAPersonsReplyChecksTheThreadsRoot(t *testing.T) {
	m, sink, st, tg, logs := targetMirror(t)
	ctx := context.Background()
	if err := m.Handle(ctx, channel, "agent-a", 5, reply(otherNote, "me too")); err != nil {
		t.Fatal(err)
	}
	if len(sink.posts) != 0 || st.pos != 5 || !strings.Contains(logs.String(), "post="+otherAsk) {
		t.Fatalf("posts %+v pos %d log %q", sink.posts, st.pos, logs.String())
	}
	if tg.read[len(tg.read)-1] != otherAsk {
		t.Fatalf("the root was not read: %v", tg.read)
	}
	if err := m.Handle(ctx, channel, "agent-a", 6, react(message.Reaction, otherNote)); err != nil {
		t.Fatal(err)
	}
	if len(sink.reacted) != 1 {
		t.Fatalf("reacted %v", sink.reacted)
	}
	tg.err, tg.errOn = statusErr(503), personPost // the root's read may pass: tried again
	if err := m.Handle(ctx, channel, "agent-a", 7, reply(personNote, "x")); err == nil || len(sink.posts) != 0 {
		t.Fatalf("a failed read of the root must be retried: %v %+v", err, sink.posts)
	}
}

const copyPost = "cccccccccccccccccccccccccc" // the bridge's own copy of agent-b's earlier post

// #1304: a new agent continues a thread whose root an earlier agent's bot wrote,
// as long as that root is the bridge's own copy of a message of this home: on
// NATS every agent of the home may answer it. A person's reply in that thread
// passes by its root.
func TestAReplyInAThreadOfThisHomesOwnCopyIsWritten(t *testing.T) {
	m, sink, st, tg, _ := targetMirror(t)
	st.posts[3] = Post{ID: copyPost}
	tg.posts[copyPost] = Target{ID: copyPost, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true}
	tg.posts[personNote] = Target{ID: personNote, ChannelID: "chan", RootID: copyPost, AuthorName: "dembaca"}
	ctx := context.Background()
	if err := m.Handle(ctx, channel, "agent-a", 5, reply(copyPost, "continuing")); err != nil {
		t.Fatal(err)
	}
	if err := m.Handle(ctx, channel, "agent-a", 6, reply(personNote, "done")); err != nil {
		t.Fatal(err)
	}
	if len(sink.posts) != 2 {
		t.Fatalf("%+v", sink.posts)
	}
	for _, p := range sink.posts {
		if p.root != copyPost {
			t.Fatalf("%+v", sink.posts)
		}
	}
}

// A bot's post the bridge holds no copy record of passes no better than before, whatever
// its props say; another agent's ask stays out; so does a copy in another channel.
func TestABotsPostThatIsNoCopyOfThisHomeStaysRefused(t *testing.T) {
	ctx := context.Background()
	for name, tc := range map[string]struct {
		known  Post
		target Target
	}{
		"no record":   {Post{}, Target{ID: copyPost, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true}},
		"another ask": {Post{ID: copyPost, Asker: "agent-b"}, Target{ID: copyPost, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true}},
		"old ask":     {Post{ID: copyPost, Answers: []string{"A", "B"}}, Target{ID: copyPost, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true}},
		"a reaction":  {Post{ID: copyPost, Reaction: true}, Target{ID: copyPost, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true}},
		"elsewhere":   {Post{ID: copyPost}, Target{ID: copyPost, ChannelID: "elsewhere", AuthorName: "agent-b-bot", AuthorBot: true}},
		"deleted":     {Post{ID: copyPost}, Target{ID: copyPost, ChannelID: "chan", DeleteAt: 1, AuthorName: "agent-b-bot", AuthorBot: true}},
		"webhook":     {Post{ID: copyPost}, Target{ID: copyPost, ChannelID: "chan", Webhook: true, AuthorName: "agent-b-bot", AuthorBot: true}},
	} {
		m, sink, st, tg, logs := targetMirror(t)
		if tc.known.ID != "" {
			st.posts[3] = tc.known
		}
		tg.posts[copyPost] = tc.target
		if err := m.Handle(ctx, channel, "agent-a", 5, reply(copyPost, "hi")); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if len(sink.posts) != 0 || !strings.Contains(logs.String(), "naming a Mattermost post is not written") {
			t.Errorf("%s: written %+v, log %q", name, sink.posts, logs.String())
		}
	}
}

// A failed read of the way back may pass and is tried again.
func TestAFailedReadOfTheWayBackIsTriedAgain(t *testing.T) {
	m, sink, st, tg, _ := targetMirror(t)
	tg.posts[copyPost] = Target{ID: copyPost, ChannelID: "chan", AuthorName: "agent-b-bot", AuthorBot: true}
	m.Store = failingSeq{st}
	err := m.Handle(context.Background(), channel, "agent-a", 5, reply(copyPost, "hi"))
	if err == nil {
		t.Fatal("no retry")
	}
	if len(sink.posts) != 0 || st.pos != 0 {
		t.Fatalf("written or moved on: %+v %d", sink.posts, st.pos)
	}
}

type failingSeq struct{ *fakeStore }

func (failingSeq) Seq(context.Context, string, string) (uint64, bool, error) {
	return 0, false, errors.New("kv unavailable")
}

// The copy table says why a reply was refused, so the agent can be told (#1304); a
// refused thread's root gives its own reason.
func TestARefusedReplyIsRecordedWithItsReason(t *testing.T) {
	m, _, _, _, _ := targetMirror(t)
	m.Copies = &Copies{}
	ctx := context.Background()
	for seq, root := range map[uint64]string{5: otherAsk, 6: otherNote} {
		if err := m.Handle(ctx, channel, "agent-a", seq, reply(root, "hi")); err != nil {
			t.Fatal(err)
		}
		cp, _, _ := m.Copies.Lookup("home", seq)
		if cp.PostID != "" || !strings.Contains(cp.Why, "a bot's post, not the sender's own") {
			t.Fatalf("seq %d: %+v", seq, cp)
		}
	}
}

// #1435: a post id the agent names itself must not tell it that the post exists
// elsewhere: unknown, deleted, unreadable and another channel's give one reason
// and code, whatever kind of post the other channel holds; the log keeps the case.
func TestAPostThatIsNotHereGetsOneReason(t *testing.T) {
	ctx := context.Background()
	for name, tc := range map[string]struct {
		target Target
		err    error
		logged string
	}{
		"unknown":               {err: statusErr(404), logged: "not readable"},
		"no right to read":      {err: statusErr(403), logged: "not readable"},
		"another post":          {target: Target{ID: personNote, ChannelID: "chan"}, logged: "another post came back"},
		"deleted":               {target: Target{ID: personPost, ChannelID: "chan", DeleteAt: 1}, logged: "deleted"},
		"other channel":         {target: Target{ID: personPost, ChannelID: "elsewhere"}, logged: "a post of another channel"},
		"other channel webhook": {target: Target{ID: personPost, ChannelID: "elsewhere", Webhook: true}, logged: "a post of another channel"},
		"other channel system":  {target: Target{ID: personPost, ChannelID: "elsewhere", Type: "system_join_channel"}, logged: "a post of another channel"},
		"other channel bot":     {target: Target{ID: personPost, ChannelID: "elsewhere", AuthorBot: true}, logged: "a post of another channel"},
	} {
		m, _, _, tg, logs := targetMirror(t)
		tg.posts = map[string]Target{personPost: tc.target}
		tg.err = tc.err
		got, ok, err := m.target(ctx, "chan", "agent-a", "", personPost)
		if err != nil || ok {
			t.Errorf("%s: not refused: %v %v", name, ok, err)
		}
		want := [2]string{whyNoTarget, CodeTargetUnreadable}
		if told := [2]string{got.Why, got.Code}; told != want {
			t.Errorf("%s: the agent is told %q", name, told)
		}
		if !strings.Contains(logs.String(), tc.logged) {
			t.Errorf("%s: log %q", name, logs.String())
		}
	}
}

// #1304: a reply Mattermost itself refuses (the thread deleted between the
// check and the write) is recorded with its reason too.
func TestAReplyMattermostRefusesIsRecordedWithItsReason(t *testing.T) {
	m, sink, _, _, _ := targetMirror(t)
	m.Copies = &Copies{}
	sink.err = &Refused{Status: 400, Err: errors.New("bad post")}
	err := m.Handle(context.Background(), channel, "agent-a", 8, reply(personPost, "ok"))
	var refused *Refused
	if !errors.As(err, &refused) {
		t.Fatalf("%v", err)
	}
	// no entry would read as the zero Copy, whose Why is empty
	cp, _, _ := m.Copies.Lookup("home", 8)
	if cp.Why != WhyRefused {
		t.Fatalf("%+v", cp)
	}
	if cp.PostID != "" {
		t.Fatalf("%+v", cp)
	}
}

func TestAWrittenReplyIsRecordedWithoutAReason(t *testing.T) {
	m, _, _, _, _ := targetMirror(t)
	m.Copies = &Copies{}
	if err := m.Handle(context.Background(), channel, "agent-a", 7, reply(personPost, "ok")); err != nil {
		t.Fatal(err)
	}
	cp, ok, _ := m.Copies.Lookup("home", 7)
	if !ok {
		t.Fatal("no copy recorded")
	}
	if cp.PostID == "" || cp.Why != "" {
		t.Fatalf("%+v", cp)
	}
}

// A 401 on the read of the named post says the bridge's token is invalid, nothing about
// the post: the message is tried again, as a write is. A 403 is final (#1354).
func TestA401ReadingTheNamedPostIsRetriedAndA403IsNot(t *testing.T) {
	for status, retried := range map[int]bool{401: true, 403: false} {
		m, sink, st, tg, _ := targetMirror(t)
		tg.err = statusErr(status)
		err := m.Handle(context.Background(), channel, "agent-a", 7,
			message.Msg{Kind: message.Post, Text: "on it", MMRoot: personPost})
		if got := err != nil; got != retried {
			t.Fatalf("%d: %v", status, err)
		}
		if moved := st.pos == 7; moved == retried {
			t.Fatalf("%d: position %d", status, st.pos)
		}
		if len(sink.posts) != 0 {
			t.Fatalf("%d: %d posts", status, len(sink.posts))
		}
	}
}

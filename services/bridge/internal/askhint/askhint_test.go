package askhint

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"reflect"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

var quiet = slog.New(slog.NewTextHandler(io.Discard, nil))

func rec(hints string, iat, exp int64) []byte {
	b, _ := json.Marshal(map[string]any{"v": 1, "hints": json.RawMessage(hints), "iat": iat, "exp": exp})
	return b
}

func same(t *testing.T, name string, got, want any) {
	t.Helper()
	if !reflect.DeepEqual(got, want) {
		t.Errorf("%s: got %+v, want %+v", name, got, want)
	}
}

// RT-6.11 step 11 (#1265): the record is read as strictly as the host's own decoder reads it.
func TestDecodeTakesAGoodRecord(t *testing.T) {
	good := rec(`[{"ask":"n1:home:42","emoji":"+1","at":100},{"ask":"`+strings.Repeat("a", 26)+`","emoji":"","at":5}]`, 1000, 2000)
	got, err := Decode(good)
	same(t, "error", err, nil)
	same(t, "record", got, Record{Iat: 1000, Exp: 2000, Hints: []Hint{
		{"n1:home:42", "+1", 100}, {strings.Repeat("a", 26), "", 5}}})
}

func TestDecodeRefusesWholeWhatTheHostsDecoderRefuses(t *testing.T) {
	for name, bad := range map[string][]byte{
		"unknown top key": []byte(`{"v":1,"hints":[],"iat":1,"exp":2,"more":0}`),
		"missing key":     []byte(`{"v":1,"hints":[],"iat":1}`),
		"too long valid":  rec(`[]`, 1, 1+Valid+1),
		"a name in it":    rec(`[{"ask":"n1:home:1","emoji":"+1","at":1,"who":"x"}]`, 1, 2),
		"malformed ask":   rec(`[{"ask":"no id","emoji":"+1","at":1}]`, 1, 2),
		"malformed emoji": rec(`[{"ask":"n1:home:1","emoji":"+1 ","at":1}]`, 1, 2),
		"a repeat":        rec(`[{"ask":"n1:home:1","emoji":"+1","at":1},{"ask":"n1:home:1","emoji":"","at":2}]`, 1, 2),
		"negative time":   rec(`[{"ask":"n1:home:1","emoji":"+1","at":-1}]`, 1, 2),
		"not json":        []byte("nope"),
		"upper case keys": []byte(`{"V":1,"IAT":1,"Exp":2,"Hints":[]}`),
		"a key twice":     []byte(`{"v":1,"V":1,"iat":1,"exp":2}`),
		"upper case hint": rec(`[{"Ask":"n1:home:1","emoji":"+1","at":1}]`, 1, 2),
	} {
		_, err := Decode(bad)
		if err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestSubjectNamesTheHomeAndTheAgent(t *testing.T) {
	h, a, ok := Subject("presence", "presence.askhint.home.agent-x")
	same(t, "subject", []any{h, a, ok}, []any{"home", "agent-x", true})
}

func TestSubjectRefusesAnyOtherSubject(t *testing.T) {
	for _, s := range []string{"presence.ask.home.agent-x", "presence.askhint.home", "presence.askhint.Home.a", "x.askhint.home.a", "presence.askhint.home.a.b"} {
		_, _, ok := Subject("presence", s)
		same(t, s, ok, false)
	}
}

// fakes of the three things the Poster asks for

type fakes struct {
	threads map[uint64]string
	marked  map[uint64]bool
	notes   []Note
	fail    error
}

func (f *fakes) Thread(_ context.Context, ask Ask) (string, bool, error) {
	root, ok := f.threads[ask.Seq]
	return root, ok, nil
}
func (f *fakes) Marked(_ context.Context, ask Ask) (bool, error) { return f.marked[ask.Seq], nil }
func (f *fakes) SetMarked(_ context.Context, ask Ask, on bool) error {
	f.marked[ask.Seq] = on
	return nil
}
func (f *fakes) Post(_ context.Context, note Note) error {
	if f.fail != nil {
		return f.fail
	}
	f.notes = append(f.notes, note)
	return nil
}

var at0 = time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)

func poster(console string) (*Poster, *fakes) {
	f := &fakes{threads: map[uint64]string{42: "mmask", 43: "mmroot"}, marked: map[uint64]bool{}}
	return &Poster{Log: quiet, Console: console, Threads: f, Marks: f, Notes: f,
		Now:       func() time.Time { return at0.Add(time.Minute) },
		ChannelID: func(context.Context, string) (string, error) { return "chan", nil }}, f
}

func handle(p *Poster, data []byte, at time.Time) error {
	return p.Handle(context.Background(), Delivery{Home: "home", Agent: "agent-x", Data: data, At: at})
}

// RT-6.11 step 11: one note per ask, in the ask's thread, with the link to that ask on the Asks page.
func TestOneNotePerAskInItsThread(t *testing.T) {
	p, f := poster("https://console.example.org")
	data := rec(`[{"ask":"n1:home:42","emoji":"+1","at":1},{"ask":"n1:home:43","emoji":"-1","at":2}]`, 1000, 2000)
	for range 3 { // the host renews a live hint: the later records say nothing new
		same(t, "error", handle(p, data, at0), nil)
	}
	same(t, "notes", len(f.notes), 2)
	same(t, "threads", []string{f.notes[0].Channel + f.notes[0].Root, f.notes[1].Channel + f.notes[1].Root},
		[]string{"chanmmask", "chanmmroot"})
}

func TestTheNoteNamesTheEmojiAndLinksTheAsk(t *testing.T) {
	p, f := poster("https://console.example.org")
	_ = handle(p, rec(`[{"ask":"n1:home:42","emoji":"+1","at":1}]`, 1000, 2000), at0)
	same(t, "thumb", strings.Contains(f.notes[0].Text, "Your 👍 here was not counted"), true)
	same(t, "link", strings.Contains(f.notes[0].Text, "https://console.example.org/?agent=agent-x&ask=n1%3Ahome%3A42&view=asks"), true)
}

func TestNothingWithoutAConsoleAddress(t *testing.T) {
	p, f := poster("")
	_ = handle(p, rec(`[{"ask":"n1:home:42","emoji":"+1","at":1}]`, 1000, 2000), at0)
	same(t, "notes", len(f.notes)+len(f.marked), 0)
}

func TestNothingForAnAskInTheChat(t *testing.T) {
	p, f := poster("https://c.example.org")
	_ = handle(p, rec(`[{"ask":"`+strings.Repeat("b", 26)+`","emoji":"+1","at":1}]`, 1000, 2000), at0)
	same(t, "notes", len(f.notes), 0)
}

func TestNothingFromAStaleRecord(t *testing.T) {
	p, f := poster("https://c.example.org")
	_ = handle(p, rec(`[{"ask":"n1:home:42","emoji":"+1","at":1}]`, 1000, 2000), at0.Add(-time.Hour)) // a replay after a start
	same(t, "notes", len(f.notes), 0)
}

func TestAFailedPostTakesTheMarkerBackAndTheNextRenewalTriesAgain(t *testing.T) {
	p, f := poster("https://c.example.org")
	data := rec(`[{"ask":"n1:home:42","emoji":"+1","at":1}]`, 1000, 2000)
	f.fail = errors.New("503")
	same(t, "error", handle(p, data, at0), f.fail)
	same(t, "marker after a failed post", f.marked[42], false)
	f.fail = nil
	same(t, "second try", handle(p, data, at0), nil)
	same(t, "posted", []any{len(f.notes), f.marked[42]}, []any{1, true})
}

func TestAnAskWhoseCopyIsNotKnownYetIsLeftForTheNextRenewal(t *testing.T) {
	p, f := poster("https://c.example.org")
	_ = handle(p, rec(`[{"ask":"n1:home:99","emoji":"+1","at":1}]`, 1000, 2000), at0)
	same(t, "nothing", len(f.notes)+len(f.marked), 0)
}

// The hint comes from an agent's own subject, which may name any sequence of its home: the
// bridge takes the thread only of an ask that agent sent (the review of #1274).
type posts map[uint64]mirror.Post

type store struct {
	mirror.Store
	posts posts
}

func (s store) Post(_ context.Context, _ string, seq uint64) (mirror.Post, bool, error) {
	p, ok := s.posts[seq]
	return p, ok, nil
}

func thread(posts posts, agent string, seq uint64) (string, bool) {
	root, ok, _ := Backing{Store: store{posts: posts}}.Thread(context.Background(), Ask{Home: "home", Agent: agent, Seq: seq})
	return root, ok
}

func TestAHintFindsTheThreadOfItsOwnAgentsAskOnly(t *testing.T) {
	all := posts{1: {ID: "ask1", Asker: "agent-x"}, 2: {ID: "ask2", Asker: "agent-y"}, 3: {ID: "human"},
		4: {ID: "reply", RootID: "ask1", Asker: "agent-x"}, 5: {ID: "ask1", Asker: "agent-x", Reaction: true}}
	root, ok := thread(all, "agent-x", 1)
	same(t, "its own ask", []any{root, ok}, []any{"ask1", true})
	root, ok = thread(all, "agent-x", 4)
	same(t, "a reply of its own ask", []any{root, ok}, []any{"ask1", true})
	for _, seq := range []uint64{2, 3, 5, 6} { // another agent's ask, a person's post, a reaction, nothing
		_, ok = thread(all, "agent-x", seq)
		same(t, "seq "+strconv.FormatUint(seq, 10), ok, false)
	}
}

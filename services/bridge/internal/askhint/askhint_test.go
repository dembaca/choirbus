package askhint

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"reflect"
	"strings"
	"testing"
	"time"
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
	notes   []string // "<channel> <root> <text>"
	fail    error
}

func (f *fakes) Thread(_ context.Context, _ string, seq uint64) (string, bool, error) {
	root, ok := f.threads[seq]
	return root, ok, nil
}
func (f *fakes) Marked(_ context.Context, _ string, seq uint64) (bool, error) {
	return f.marked[seq], nil
}
func (f *fakes) SetMarked(_ context.Context, _ string, seq uint64, on bool) error {
	f.marked[seq] = on
	return nil
}
func (f *fakes) Note(_ context.Context, channel, root, text string) error {
	if f.fail != nil {
		return f.fail
	}
	f.notes = append(f.notes, channel+" "+root+" "+text)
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
	return p.Handle(context.Background(), "home", "agent-x", data, at)
}

// RT-6.11 step 11: one note per ask, in the ask's thread, with the link to that ask on the Asks page.
func TestOneNotePerAskInItsThread(t *testing.T) {
	p, f := poster("https://console.example.org")
	data := rec(`[{"ask":"n1:home:42","emoji":"+1","at":1},{"ask":"n1:home:43","emoji":"-1","at":2}]`, 1000, 2000)
	for range 3 { // the host renews a live hint: the later records say nothing new
		same(t, "error", handle(p, data, at0), nil)
	}
	same(t, "notes", len(f.notes), 2)
	same(t, "threads", []bool{strings.HasPrefix(f.notes[0], "chan mmask "), strings.HasPrefix(f.notes[1], "chan mmroot ")}, []bool{true, true})
}

func TestTheNoteNamesTheEmojiAndLinksTheAsk(t *testing.T) {
	p, f := poster("https://console.example.org")
	_ = handle(p, rec(`[{"ask":"n1:home:42","emoji":"+1","at":1}]`, 1000, 2000), at0)
	same(t, "thumb", strings.Contains(f.notes[0], "Your 👍 here was not counted"), true)
	same(t, "link", strings.Contains(f.notes[0], "https://console.example.org/?agent=agent-x&ask=n1%3Ahome%3A42&view=asks"), true)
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

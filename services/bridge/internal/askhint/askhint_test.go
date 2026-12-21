package askhint

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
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

// RT-6.11 step 9 (#1265): the record is read as strictly as the host's own decoder reads it.
func TestDecodeIsAsStrictAsTheHostsDecoder(t *testing.T) {
	good := rec(`[{"ask":"n1:home:42","emoji":"+1","at":100},{"ask":"`+strings.Repeat("a", 26)+`","emoji":"","at":5}]`, 1000, 2000)
	got, err := Decode(good)
	if err != nil || len(got.Hints) != 2 || got.Hints[0] != (Hint{"n1:home:42", "+1", 100}) || got.Exp != 2000 {
		t.Fatalf("good record: %+v %v", got, err)
	}
	for name, bad := range map[string][]byte{
		"unknown top key": []byte(`{"v":1,"hints":[],"iat":1,"exp":2,"more":0}`),
		"missing key":     []byte(`{"v":1,"hints":[],"iat":1}`),
		"version":         rec(`[]`, 1, 2)[:0],
		"too long valid":  rec(`[]`, 1, 1+Valid+1),
		"a name in it":    rec(`[{"ask":"n1:home:1","emoji":"+1","at":1,"who":"x"}]`, 1, 2),
		"malformed ask":   rec(`[{"ask":"no id","emoji":"+1","at":1}]`, 1, 2),
		"malformed emoji": rec(`[{"ask":"n1:home:1","emoji":"+1 ","at":1}]`, 1, 2),
		"a repeat":        rec(`[{"ask":"n1:home:1","emoji":"+1","at":1},{"ask":"n1:home:1","emoji":"","at":2}]`, 1, 2),
		"negative time":   rec(`[{"ask":"n1:home:1","emoji":"+1","at":-1}]`, 1, 2),
		"not json":        []byte("nope"),
	} {
		if _, err := Decode(bad); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestSubjectNamesTheHomeAndTheAgentAndNothingElse(t *testing.T) {
	if h, a, ok := Subject("presence", "presence.askhint.home.agent-x"); !ok || h != "home" || a != "agent-x" {
		t.Errorf("got %q %q %v", h, a, ok)
	}
	for _, s := range []string{"presence.ask.home.agent-x", "presence.askhint.home", "presence.askhint.Home.a", "x.askhint.home.a", "presence.askhint.home.a.b"} {
		if _, _, ok := Subject("presence", s); ok {
			t.Errorf("%q accepted", s)
		}
	}
}

type store struct{ posts map[uint64]mirror.Post }

func (s store) Post(_ context.Context, _ string, seq uint64) (mirror.Post, bool, error) {
	p, ok := s.posts[seq]
	return p, ok, nil
}

type answers struct{ m map[uint64]mirror.Answer }

func (a *answers) Answer(_ context.Context, _ string, ask uint64, token string) (mirror.Answer, bool, error) {
	if token != Mark {
		panic("a person's answer was read")
	}
	v, ok := a.m[ask]
	return v, ok, nil
}
func (a *answers) SetAnswer(_ context.Context, _ string, ask uint64, token string, v mirror.Answer) error {
	if token != Mark {
		panic("a person's answer was written")
	}
	a.m[ask] = v
	return nil
}

type sink struct {
	mirror.Sink
	posts []struct{ channel, text, root string }
	fail  error
}

func (s *sink) Create(_ context.Context, channel, text, root string, _ map[string]any) (string, error) {
	if s.fail != nil {
		return "", s.fail
	}
	s.posts = append(s.posts, struct{ channel, text, root string }{channel, text, root})
	return "p1", nil
}

var at0 = time.Date(2026, 12, 21, 10, 0, 0, 0, time.UTC)

func poster(console string) (*Poster, *sink, *answers) {
	sk, an := &sink{}, &answers{m: map[uint64]mirror.Answer{}}
	return &Poster{Log: quiet, Console: console,
		Store:   store{posts: map[uint64]mirror.Post{42: {ID: "mmask", RootID: ""}, 43: {ID: "mmreply", RootID: "mmroot"}}},
		Answers: an, Sink: sk, Now: func() time.Time { return at0.Add(time.Minute) },
		ChannelID: func(context.Context, string) (string, error) { return "chan", nil }}, sk, an
}

// RT-6.11 step 9: one note per ask, in the ask's thread, with the link to that ask on the Asks page.
func TestOnePostPerAskInItsThreadWithTheLinkToTheAsksPage(t *testing.T) {
	p, sk, _ := poster("https://console.example.org")
	data := rec(`[{"ask":"n1:home:42","emoji":"+1","at":1},{"ask":"n1:home:43","emoji":"-1","at":2}]`, 1000, 2000)
	for range 3 { // the host renews a live hint: the second and third record say nothing new
		if err := p.Handle(context.Background(), "home", "agent-x", data, at0); err != nil {
			t.Fatal(err)
		}
	}
	if len(sk.posts) != 2 {
		t.Fatalf("posts %v", sk.posts)
	}
	first, second := sk.posts[0], sk.posts[1]
	if first.root != "mmask" || second.root != "mmroot" || first.channel != "chan" {
		t.Errorf("threads %+v %+v", first, second)
	}
	if !strings.Contains(first.text, "Your 👍 here was not counted") || !strings.Contains(second.text, "Your 👎 here") {
		t.Errorf("texts %q %q", first.text, second.text)
	}
	if !strings.Contains(first.text, "https://console.example.org/?agent=agent-x&ask=n1%3Ahome%3A42&view=asks") {
		t.Errorf("no link: %q", first.text)
	}
}

func TestNothingWithoutAConsoleAddressAnAskInTheChatOrAStaleRecord(t *testing.T) {
	data := rec(`[{"ask":"n1:home:42","emoji":"+1","at":1},{"ask":"`+strings.Repeat("b", 26)+`","emoji":"+1","at":1}]`, 1000, 2000)
	p, sk, an := poster("")
	_ = p.Handle(context.Background(), "home", "agent-x", data, at0)
	if len(sk.posts) != 0 || len(an.m) != 0 {
		t.Errorf("a post without a console address: %v", sk.posts)
	}
	p, sk, _ = poster("https://c.example.org")
	_ = p.Handle(context.Background(), "home", "agent-x", data, at0)
	if len(sk.posts) != 1 { // the NATS ask only: an ask in Mattermost is answered in the chat
		t.Errorf("posts %v", sk.posts)
	}
	p, sk, _ = poster("https://c.example.org")
	_ = p.Handle(context.Background(), "home", "agent-x", data, at0.Add(-time.Hour)) // a replay after a start
	if len(sk.posts) != 0 {
		t.Errorf("a stale record posted: %v", sk.posts)
	}
}

func TestAFailedPostTakesTheMarkerBackAndTheNextRenewalTriesAgain(t *testing.T) {
	p, sk, an := poster("https://c.example.org")
	data := rec(`[{"ask":"n1:home:42","emoji":"+1","at":1}]`, 1000, 2000)
	sk.fail = errors.New("503")
	if err := p.Handle(context.Background(), "home", "agent-x", data, at0); err == nil {
		t.Fatal("no error")
	}
	if an.m[42].Noted {
		t.Fatal("the marker stands after a failed post")
	}
	sk.fail = nil
	if err := p.Handle(context.Background(), "home", "agent-x", data, at0); err != nil || len(sk.posts) != 1 || !an.m[42].Noted {
		t.Fatalf("second try: %v %v %v", err, sk.posts, an.m)
	}
}

func TestAnAskWhoseCopyIsNotKnownYetIsLeftForTheNextRenewal(t *testing.T) {
	p, sk, an := poster("https://c.example.org")
	data := rec(`[{"ask":"n1:home:99","emoji":"+1","at":1}]`, 1000, 2000)
	if err := p.Handle(context.Background(), "home", "agent-x", data, at0); err != nil || len(sk.posts) != 0 || len(an.m) != 0 {
		t.Errorf("%v %v %v", err, sk.posts, an.m)
	}
}

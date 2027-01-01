package message

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

func TestDecodeAPostAndAReaction(t *testing.T) {
	m, err := Decode([]byte(`{"v":1,"kind":"post","text":"hello","props":{"a2a.kind":"TASK"}}`), "a2a.")
	if err != nil || m.Kind != Post || m.Text != "hello" || m.Root != nil {
		t.Fatalf("%+v %v", m, err)
	}
	root := uint64(7)
	m, err = Decode([]byte(`{"v":1,"kind":"post","text":"reply","root":7}`), "a2a.")
	if err != nil || m.Root == nil || *m.Root != root {
		t.Fatalf("%+v %v", m, err)
	}
	m, err = Decode([]byte(`{"v":1,"kind":"reaction","ref":3,"emoji":"thumbsup"}`), "a2a.")
	if err != nil || m.Ref == nil || *m.Ref != 3 || m.Emoji != "thumbsup" {
		t.Fatalf("%+v %v", m, err)
	}
}

func TestDecodeRefusesWhatIsNoMessage(t *testing.T) {
	for _, body := range []string{``, `{}`, `{"v":2,"kind":"post","text":"x"}`, `{"v":1,"kind":"nope"}`,
		`{"v":1,"kind":"post","text":"x","ref":1}`,
		`{"v":1,"kind":"reaction","emoji":"thumbsup"}`, `{"v":1,"kind":"reaction","ref":0,"emoji":"x"}`,
		`{"v":1,"kind":"reaction","ref":1}`, `{"v":1,"kind":"post","text":"x","root":0}`,
		`{"v":1,"v":1,"kind":"post","text":"x"}`,             // duplicate key
		`{"v":1,"kind":"post","text":"x","props":{"k":"v"}}`, // prop without the bus prefix
		`{"v":1,"kind":"post","text":"x","props":{"a2a.k":["not","simple"]}}`,
	} {
		if _, err := Decode([]byte(body), "a2a."); err == nil {
			t.Errorf("accepted %q", body)
		}
	}
	// empty text is a post on the Python side too
	if m, err := Decode([]byte(`{"v":1,"kind":"post","text":""}`), "a2a."); err != nil || m.Text != "" {
		t.Fatalf("empty text: %v", err)
	}
	// invalid UTF-8 is refused, not replaced
	if _, err := Decode([]byte("{\"v\":1,\"kind\":\"post\",\"text\":\"\xff\"}"), "a2a."); err == nil {
		t.Fatal("invalid UTF-8 accepted")
	}
}

func TestSenderIsTheLastToken(t *testing.T) {
	if got := Sender("bus.ch.home.agent-x"); got != "agent-x" {
		t.Fatalf("%q", got)
	}
}

// RT-6.42 step 13, plan B piece 7: a post may name a Mattermost post as its
// root and a reaction the Mattermost post it reacts to, never beside a
// sequence, and only by a Mattermost id.
func TestDecodeAMattermostPostNamedByItsId(t *testing.T) {
	const id = "qqqqqqqqqqqqqqqqqqqqqqqqqq"
	m, err := Decode([]byte(`{"v":1,"kind":"post","text":"on it","root":null,"mm_root":"`+id+`"}`), "a2a.")
	if err != nil || m.MMRoot != id || m.Root != nil {
		t.Fatalf("%+v %v", m, err)
	}
	m, err = Decode([]byte(`{"v":1,"kind":"unreaction","ref":null,"emoji":"eyes","mm_ref":"`+id+`"}`), "a2a.")
	if err != nil || m.MMRef != id || m.Ref != nil || m.Kind != Unreaction {
		t.Fatalf("%+v %v", m, err)
	}
	for _, body := range []string{
		`{"v":1,"kind":"post","text":"x","root":3,"mm_root":"` + id + `"}`,
		`{"v":1,"kind":"post","text":"x","mm_root":"n1:home:3"}`,
		`{"v":1,"kind":"post","text":"x","mm_root":"QQQQQQQQQQQQQQQQQQQQQQQQQQ"}`,
		`{"v":1,"kind":"post","text":"x","mm_ref":"` + id + `"}`,
		`{"v":1,"kind":"reaction","emoji":"x","ref":3,"mm_ref":"` + id + `"}`,
		`{"v":1,"kind":"reaction","emoji":"x","mm_root":"` + id + `"}`,
		`{"v":1,"kind":"reaction","emoji":"x","mm_ref":""}`,
	} {
		if _, err := Decode([]byte(body), "a2a."); err == nil {
			t.Errorf("accepted %s", body)
		}
	}
}

// RT-6.33, plan B piece 8 (#411): a post may carry 1 to 10 Mattermost file
// ids, none twice; absent or empty is no files, and nothing else carries any.
func TestDecodeAPostsFiles(t *testing.T) {
	const a, b = "aaaaaaaaaaaaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbbbbbbbbbbbb"
	m, err := Decode([]byte(`{"v":1,"kind":"post","text":"see","files":["`+a+`","`+b+`"]}`), "a2a.")
	if err != nil || len(m.Files) != 2 || m.Files[0] != a || m.Files[1] != b {
		t.Fatalf("%+v %v", m, err)
	}
	for _, body := range []string{`{"v":1,"kind":"post","text":"x"}`, `{"v":1,"kind":"post","text":"x","files":[]}`,
		`{"v":1,"kind":"post","text":"x","files":null}`, `{"v":1,"kind":"reaction","ref":3,"emoji":"x","files":[]}`} {
		if m, err := Decode([]byte(body), "a2a."); err != nil || m.Files != nil {
			t.Errorf("%s: %+v %v", body, m, err)
		}
	}
	ten := ""
	for i := 0; i < 11; i++ {
		if i > 0 {
			ten += ","
		}
		ten += `"` + string(rune('a'+i)) + `aaaaaaaaaaaaaaaaaaaaaaaaa"`
	}
	for _, body := range []string{
		`{"v":1,"kind":"post","text":"x","files":[` + ten + `]}`,  // 11 ids
		`{"v":1,"kind":"post","text":"x","files":["` + a + `x"]}`, // 27 characters
		`{"v":1,"kind":"post","text":"x","files":["AAAAAAAAAAAAAAAAAAAAAAAAAA"]}`,
		`{"v":1,"kind":"post","text":"x","files":["` + a + `","` + a + `"]}`, // twice
		`{"v":1,"kind":"post","text":"x","files":"` + a + `"}`,               // no list
		`{"v":1,"kind":"post","text":"x","files":[7]}`,
		`{"v":1,"kind":"post","text":"x","files":["` + a + `",7]}`, // one not a string
		`{"v":1,"kind":"post","text":"x","files":["` + a + `",null]}`,
		`{"v":1,"kind":"post","text":"x","files":[["` + a + `"]]}`,
		`{"v":1,"kind":"reaction","ref":3,"emoji":"x","files":["` + a + `"]}`,
		`{"v":1,"kind":"unreaction","ref":3,"emoji":"x","files":["` + a + `"]}`,
	} {
		if _, err := Decode([]byte(body), "a2a."); err == nil {
			t.Errorf("accepted %s", body)
		}
	}
}

// Mixed versions: the decoder ignores a key it does not know, as before
// #411, so a message of a newer sender with a future key is mirrored as it
// was (and a bridge before #411 read `files` that way: it mirrored the post
// without its files).
func TestDecodeIgnoresAnUnknownFutureKey(t *testing.T) {
	m, err := Decode([]byte(`{"v":1,"kind":"post","text":"hi","future":{"x":[1]}}`), "a2a.")
	if err != nil || m.Kind != Post || m.Text != "hi" || m.Files != nil {
		t.Fatalf("%+v %v", m, err)
	}
}

// #1892: Decode's whole behaviour pinned before its split — each kind of post
// decoded whole, each refusal with its exact text, and which refusal comes
// first when two things are wrong, so the split moves nothing: same messages,
// same texts, same order.
func TestDecodePinsEveryKindAndRefusal(t *testing.T) {
	const P = "a2a."
	const id = "qqqqqqqqqqqqqqqqqqqqqqqqqq"
	const id2 = "aaaaaaaaaaaaaaaaaaaaaaaaaa"
	u64 := func(n uint64) *uint64 { return &n }

	// Each kind of post, decoded whole.
	for _, tc := range []struct {
		name string
		body string
		want Msg
	}{
		{"post", `{"v":1,"kind":"post","text":"hi"}`, Msg{Kind: Post, Text: "hi", Props: map[string]any{}}},
		{"post empty text", `{"v":1,"kind":"post","text":""}`, Msg{Kind: Post, Props: map[string]any{}}},
		{"post root", `{"v":1,"kind":"post","text":"hi","root":42}`, Msg{Kind: Post, Text: "hi", Root: u64(42), Props: map[string]any{}}},
		{"post root null", `{"v":1,"kind":"post","text":"hi","root":null}`, Msg{Kind: Post, Text: "hi", Props: map[string]any{}}},
		{"post mm_root", `{"v":1,"kind":"post","text":"hi","mm_root":"` + id + `"}`, Msg{Kind: Post, Text: "hi", MMRoot: id, Props: map[string]any{}}},
		{"post files", `{"v":1,"kind":"post","text":"hi","files":["` + id + `","` + id2 + `"]}`, Msg{Kind: Post, Text: "hi", Files: []string{id, id2}, Props: map[string]any{}}},
		{"post props", `{"v":1,"kind":"post","text":"hi","props":{"a2a.s":"v","a2a.b":true,"a2a.n":3}}`, Msg{Kind: Post, Text: "hi", Props: map[string]any{"a2a.s": "v", "a2a.b": true, "a2a.n": json.Number("3")}}},
		{"reaction", `{"v":1,"kind":"reaction","ref":7,"emoji":"thumbsup"}`, Msg{Kind: Reaction, Ref: u64(7), Emoji: "thumbsup", Props: map[string]any{}}},
		{"reaction mm_ref", `{"v":1,"kind":"reaction","emoji":"eyes","mm_ref":"` + id + `"}`, Msg{Kind: Reaction, Emoji: "eyes", MMRef: id, Props: map[string]any{}}},
		{"unreaction", `{"v":1,"kind":"unreaction","ref":7,"emoji":"thumbsup"}`, Msg{Kind: Unreaction, Ref: u64(7), Emoji: "thumbsup", Props: map[string]any{}}},
		{"a second json value is ignored", `{"v":1,"kind":"post"}{"v":1}`, Msg{Kind: Post, Props: map[string]any{}}},
	} {
		m, err := Decode([]byte(tc.body), P)
		if err != nil || !reflect.DeepEqual(m, tc.want) {
			t.Errorf("%s: got %+v %v, want %+v", tc.name, m, err, tc.want)
		}
	}

	// Each refusal with its exact text.
	for _, tc := range []struct {
		name   string
		body   string
		prefix string
		want   string
	}{
		{"empty", ``, P, "not a bus message: empty"},
		{"oversized", strings.Repeat("a", 65537), P, "not a bus message: 65537 bytes, more than 65536"},
		{"invalid utf8", "{\"v\":1,\"kind\":\"post\",\"text\":\"\xff\"}", P, "not a bus message: not valid UTF-8"},
		{"no prefix", `{"v":1,"kind":"post","text":"hi"}`, "", "not a bus message: no props prefix"},
		{"dup key", `{"v":1,"v":1,"kind":"post"}`, P, `not a bus message: duplicate key "v"`},
		{"malformed", `{"v":1,`, P, "not a bus message: unexpected EOF"},
		{"close bracket alone", `]`, P, "not a bus message: invalid character ']' looking for beginning of value"},
		{"trailing garbage", `{"v":1,"kind":"post"} x`, P, "not a bus message: invalid character 'x' looking for beginning of value"},
		{"array body", `[1,2]`, P, "not a bus message: json: cannot unmarshal array into Go value of type struct { V *int \"json:\\\"v\\\"\"; Kind string \"json:\\\"kind\\\"\"; Text string \"json:\\\"text\\\"\"; Root *uint64 \"json:\\\"root\\\"\"; Ref *uint64 \"json:\\\"ref\\\"\"; Emoji string \"json:\\\"emoji\\\"\"; Props map[string]interface {} \"json:\\\"props\\\"\"; MMRoot *string \"json:\\\"mm_root\\\"\"; MMRef *string \"json:\\\"mm_ref\\\"\"; Files []string \"json:\\\"files\\\"\" }"},
		{"v missing", `{}`, P, "not format v1"},
		{"v2", `{"v":2,"kind":"post"}`, P, "not format v1"},
		{"mm_root on reaction", `{"v":1,"kind":"reaction","ref":1,"emoji":"x","mm_root":"` + id + `"}`, P, "mm_root is a Mattermost post id, on a post without root"},
		{"mm_root beside root", `{"v":1,"kind":"post","root":3,"mm_root":"` + id + `"}`, P, "mm_root is a Mattermost post id, on a post without root"},
		{"mm_root bad id", `{"v":1,"kind":"post","mm_root":"short"}`, P, "mm_root is a Mattermost post id, on a post without root"},
		{"mm_ref on post", `{"v":1,"kind":"post","mm_ref":"` + id + `"}`, P, "mm_ref is a Mattermost post id, on a reaction without ref"},
		{"mm_ref beside ref", `{"v":1,"kind":"reaction","ref":3,"emoji":"x","mm_ref":"` + id + `"}`, P, "mm_ref is a Mattermost post id, on a reaction without ref"},
		{"mm_ref bad id", `{"v":1,"kind":"reaction","emoji":"x","mm_ref":"short"}`, P, "mm_ref is a Mattermost post id, on a reaction without ref"},
		{"files on reaction", `{"v":1,"kind":"reaction","ref":3,"emoji":"x","files":["` + id + `"]}`, P, "files go on a post only"},
		{"11 files", `{"v":1,"kind":"post","files":["` + id + `","` + id2 + `","cccccccccccccccccccccccccc","dddddddddddddddddddddddddd","eeeeeeeeeeeeeeeeeeeeeeeeee","ffffffffffffffffffffffffff","gggggggggggggggggggggggggg","hhhhhhhhhhhhhhhhhhhhhhhhhh","iiiiiiiiiiiiiiiiiiiiiiiiii","jjjjjjjjjjjjjjjjjjjjjjjjjj","kkkkkkkkkkkkkkkkkkkkkkkkkk"]}`, P, "a post carries at most 10 files"},
		{"bad file id", `{"v":1,"kind":"post","files":["` + id + `x"]}`, P, "a file is a Mattermost file id"},
		{"dup file id", `{"v":1,"kind":"post","files":["` + id + `","` + id + `"]}`, P, "a file id is named twice"},
		{"files not list", `{"v":1,"kind":"post","files":"` + id + `"}`, P, "not a bus message: json: cannot unmarshal string into Go struct field .files of type []string"},
		{"files number", `{"v":1,"kind":"post","files":[7]}`, P, "not a bus message: json: cannot unmarshal number into .files.0 of type string"},
		{"files null", `{"v":1,"kind":"post","files":[null]}`, P, "a file is a Mattermost file id"},
		{"prop wrong prefix", `{"v":1,"kind":"post","props":{"k":"v"}}`, P, `prop "k" does not start with the bus prefix "a2a."`},
		{"prop bad type", `{"v":1,"kind":"post","props":{"a2a.k":["v"]}}`, P, `prop "a2a.k" is no string or simple value`},
		{"prop object", `{"v":1,"kind":"post","props":{"a2a.k":{}}}`, P, `prop "a2a.k" is no string or simple value`},
		{"prop null", `{"v":1,"kind":"post","props":{"a2a.k":null}}`, P, `prop "a2a.k" is no string or simple value`},
		{"post with ref", `{"v":1,"kind":"post","ref":1}`, P, "a post has no ref or emoji"},
		{"post with emoji", `{"v":1,"kind":"post","emoji":"x"}`, P, "a post has no ref or emoji"},
		{"root 0", `{"v":1,"kind":"post","root":0}`, P, "a root is a stream sequence above 0"},
		{"reaction with text", `{"v":1,"kind":"reaction","ref":1,"emoji":"x","text":"hi"}`, P, "a reaction has no text or root"},
		{"reaction with root", `{"v":1,"kind":"reaction","ref":1,"emoji":"x","root":3}`, P, "a reaction has no text or root"},
		{"reaction no ref", `{"v":1,"kind":"reaction","emoji":"x"}`, P, "a reaction needs ref"},
		{"reaction ref 0", `{"v":1,"kind":"reaction","ref":0,"emoji":"x"}`, P, "a reaction needs ref"},
		{"emoji empty", `{"v":1,"kind":"reaction","ref":1}`, P, "an emoji is one line of at most 64 characters"},
		{"emoji 65", `{"v":1,"kind":"reaction","ref":1,"emoji":"` + strings.Repeat("e", 65) + `"}`, P, "an emoji is one line of at most 64 characters"},
		{"emoji newline", "{\"v\":1,\"kind\":\"reaction\",\"ref\":1,\"emoji\":\"a\\nb\"}", P, "an emoji is one line of at most 64 characters"},
		{"unknown kind", `{"v":1,"kind":"wave"}`, P, `unknown kind "wave"`},
	} {
		if _, err := Decode([]byte(tc.body), tc.prefix); err == nil || err.Error() != tc.want {
			t.Errorf("%s: got %v, want exactly %q", tc.name, err, tc.want)
		}
	}

	// Which refusal comes first when two things are wrong.
	for _, tc := range []struct {
		name   string
		body   string
		prefix string
		want   string
	}{
		{"empty + no prefix", ``, "", "not a bus message: empty"},
		{"oversized + bad utf8", strings.Repeat("a", 65536) + "\xff", P, "not a bus message: 65537 bytes, more than 65536"},
		{"bad utf8 + no prefix", "{\"v\":1,\"text\":\"\xff\"}", "", "not a bus message: not valid UTF-8"},
		{"dup key + v missing", `{"v":1,"v":1}`, P, `not a bus message: duplicate key "v"`},
		{"v2 + mm_root bad", `{"v":2,"kind":"post","mm_root":"short"}`, P, "not format v1"},
		{"mm_root bad + mm_ref bad", `{"v":1,"kind":"post","mm_root":"short","mm_ref":"short"}`, P, "mm_root is a Mattermost post id, on a post without root"},
		{"mm_ref bad + files on reaction", `{"v":1,"kind":"reaction","emoji":"x","mm_ref":"short","files":["` + id + `"]}`, P, "mm_ref is a Mattermost post id, on a reaction without ref"},
		{"files bad + prop bad", `{"v":1,"kind":"post","files":["short"],"props":{"k":"v"}}`, P, "a file is a Mattermost file id"},
		{"prop bad + unknown kind", `{"v":1,"kind":"wave","props":{"k":"v"}}`, P, `prop "k" does not start with the bus prefix "a2a."`},
		{"post ref + root 0", `{"v":1,"kind":"post","ref":1,"root":0}`, P, "a post has no ref or emoji"},
		{"reaction text + no ref", `{"v":1,"kind":"reaction","text":"hi","emoji":"x"}`, P, "a reaction has no text or root"},
		{"reaction no ref + bad emoji", `{"v":1,"kind":"reaction","emoji":"` + strings.Repeat("e", 65) + `"}`, P, "a reaction needs ref"},
		{"unknown kind + mm_root", `{"v":1,"kind":"wave","mm_root":"` + id + `"}`, P, "mm_root is a Mattermost post id, on a post without root"},
		{"unknown kind + files", `{"v":1,"kind":"wave","files":["` + id + `"]}`, P, "files go on a post only"},
	} {
		if _, err := Decode([]byte(tc.body), tc.prefix); err == nil || err.Error() != tc.want {
			t.Errorf("order, %s: got %v, want exactly %q", tc.name, err, tc.want)
		}
	}
}

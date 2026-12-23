package permission

// The contract between the host, the bridge, the console and its page about one permission prompt (RT-6.13, ADR-022's
// amendment of 2026-12-23, #1380), as the shared vectors of tests/vectors/permission-prompt.json. Nothing in the bridge
// speaks it yet. The strict reader here is this test's own, the twin of the ones in
// mcp/tests/test_permission_prompt_vectors.py and console/web/src/trust/promptVectors.test.ts; the bridge's own code is
// held to the same file when it is built. Three things encoding/json does silently and the contract does not take: a key
// in another case, the last of two equal keys, and U+FFFD for an unpaired surrogate or a byte that is no UTF-8.

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
	"unicode/utf16"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
)

type vecBody struct {
	Why     string  `json:"why"`
	Rule    string  `json:"rule"`
	Subject string  `json:"subject"`
	Body    *string `json:"body"`
	BodyHex string  `json:"body_hex"`
	Stored  int64   `json:"stored"`
}

func (b vecBody) raw(t *testing.T) []byte {
	t.Helper()
	if b.Body != nil {
		return []byte(*b.Body)
	}
	raw, err := hex.DecodeString(b.BodyHex)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

// vecTaken is what the bridge goes on with; a nil is a null.
type vecTaken struct {
	Allow       *string `json:"allow"`
	Tool        *string `json:"tool"`
	Call        *string `json:"call"`
	Description *string `json:"description"`
}

type vecFile struct {
	Requests struct {
		Prompts []struct {
			vecBody
			Taken   vecTaken `json:"taken"`
			Dropped string   `json:"dropped"`
			Digest  string   `json:"digest"`
		} `json:"prompts"`
		Notes []struct {
			vecBody
			Close   bool    `json:"close"`
			Outcome *string `json:"outcome"`
		} `json:"notes"`
	} `json:"requests"`
	Messages struct {
		Cases []vecBody `json:"cases"`
	} `json:"messages"`
	Joined struct {
		Now   int64 `json:"now"`
		Cases []struct {
			Why      string    `json:"why"`
			Messages []vecBody `json:"messages"`
			joined
			Digest string `json:"digest"`
		} `json:"cases"`
	} `json:"joined"`
	Verdicts struct {
		Cases []vecBody `json:"cases"`
	} `json:"verdicts"`
	PromptRefs struct {
		Prefix string `json:"prefix"`
		Cases  []struct {
			Salt string `json:"salt"`
			Ref  string `json:"ref"`
		} `json:"cases"`
	} `json:"prompt_refs"`
	Chains struct {
		Now   int64  `json:"now"`
		Owner string `json:"owner"`
		Token string `json:"token"`
		Cases []struct {
			Why      string    `json:"why"`
			Request  vecBody   `json:"request"`
			Messages []vecBody `json:"messages"`
			Digest   string    `json:"digest"`
			Note     string    `json:"note"`
			Closed   []vecBody `json:"closed"`
		} `json:"cases"`
	} `json:"chains"`
}

func vectors(t *testing.T) vecFile {
	t.Helper()
	raw, err := os.ReadFile("../../../../tests/vectors/permission-prompt.json")
	if err != nil {
		t.Fatal(err)
	}
	var f vecFile
	if err := json.Unmarshal(raw, &f); err != nil {
		t.Fatal(err)
	}
	return f
}

// --- the reader ---------------------------------------------------------------

type fault string

func (f fault) Error() string { return string(f) }

// need stops the reading with its rule; ruleOf catches it.
func need(ok bool, rule string) {
	if !ok {
		panic(fault(rule))
	}
}

func ruleOf(read func()) (rule string) {
	defer func() {
		if p := recover(); p != nil {
			f, ok := p.(fault)
			if !ok {
				panic(p)
			}
			rule = string(f)
		}
	}()
	read()
	return "ok"
}

type fields map[string]json.RawMessage

var (
	vecToolRE  = regexp.MustCompile(`^[A-Za-z0-9_.:-]{1,128}$`)
	vecAgentRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`)
	vecHomeRE  = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,63}$`)
	vecIntRE   = regexp.MustCompile(`^-?(0|[1-9][0-9]*)$`)
	hex64RE    = regexp.MustCompile(`^[0-9a-f]{64}$`)
	allows     = []string{"plain", "signed", "terminal"}
	ends       = []string{"allowed", "denied", "lapsed", "terminal"}
)

func readObject(raw []byte, bound int) fields {
	need(len(raw) <= bound, "body-size")
	need(utf8.Valid(raw), "utf8")
	need(json.Valid(raw), "json")
	dec := json.NewDecoder(bytes.NewReader(raw))
	first, err := dec.Token()
	need(err == nil && first == json.Delim('{'), "object")
	out := fields{}
	for dec.More() {
		k, err := dec.Token()
		need(err == nil, "json")
		key := k.(string)
		_, dup := out[key]
		need(!dup, "duplicate-key")
		var v json.RawMessage
		need(dec.Decode(&v) == nil, "json")
		if v[0] == '-' || v[0] >= '0' && v[0] <= '9' {
			n, err := strconv.ParseInt(string(v), 10, 64)
			need(vecIntRE.Match(v) && err == nil && n < 1<<53 && n > -1<<53, "number")
		}
		out[key] = v
	}
	_, err = dec.Token()
	need(err == nil, "json")
	_, err = dec.Token()
	need(err == io.EOF, "json")
	return out
}

func (f fields) has(k string) bool { _, ok := f[k]; return ok }

func (f fields) keys(required, optional string) {
	must, may := strings.Fields(required), strings.Fields(optional)
	for _, k := range must {
		need(f.has(k), "keys")
	}
	for k := range f {
		need(slices.Contains(must, k) || slices.Contains(may, k), "keys")
	}
}

// str is a key's text, and whether it is one.
func (f fields) str(k string) (string, bool) {
	var s *string
	if json.Unmarshal(f[k], &s) != nil || s == nil {
		return "", false
	}
	return *s, true
}

func (f fields) match(k string, re *regexp.Regexp) string {
	s, ok := f.str(k)
	if !ok || !re.MatchString(s) {
		return ""
	}
	return s
}

func (f fields) oneOf(k string, words []string) string {
	s, ok := f.str(k)
	need(ok && slices.Contains(words, s), k)
	return s
}

func (f fields) number(k string) int64 {
	n, err := strconv.ParseInt(string(f[k]), 10, 64)
	need(err == nil && n >= 0, "number")
	return n
}

func (f fields) bytes(k string) []byte {
	s, ok := f.str(k)
	need(ok && !strings.ContainsAny(s, "\r\n"), k)
	raw, err := base64.RawURLEncoding.Strict().DecodeString(s)
	need(err == nil, k)
	return raw
}

func (f fields) salt() []byte {
	salt := f.bytes("salt")
	need(len(salt) == 16, "salt")
	return salt
}

// surrogateRE finds a string's \u escapes, each escaped backslash first, so that `\\ud800` is no escape.
var surrogateRE = regexp.MustCompile(`\\\\|\\u[0-9a-fA-F]{4}`)

// loneSurrogate says whether a JSON string holds half of a pair, which encoding/json reads as U+FFFD.
func loneSurrogate(raw json.RawMessage) bool {
	var high rune
	end := -1
	for _, at := range surrogateRE.FindAllIndex(raw, -1) {
		if high != 0 && at[0] != end {
			return true
		}
		n, _ := strconv.ParseUint(strings.TrimPrefix(string(raw[at[0]:at[1]]), `\u`), 16, 32)
		r := rune(n)
		switch {
		case high != 0:
			if utf16.DecodeRune(high, r) == utf8.RuneError {
				return true
			}
			high = 0
		case r >= 0xd800 && r < 0xdc00:
			high, end = r, at[1]
		case utf16.IsSurrogate(r):
			return true
		}
	}
	return high != 0
}

// textFault is why a prompt with the new keys counts as terminal, its text dropped; "" for no reason.
func textFault(f fields, allow string) string {
	if !f.has("call") && !f.has("description") {
		if allow == "signed" {
			return "offer"
		}
		return ""
	}
	if !f.has("call") || !f.has("description") {
		return "pair"
	}
	call, ok1 := f.str("call")
	description, ok2 := f.str("description")
	switch {
	case !ok1 || !ok2:
		return "type"
	case loneSurrogate(f["call"]) || loneSurrogate(f["description"]):
		return "encoding"
	case len(call)+len(description) > 4096:
		return "text-size"
	case call == "" || allow == "signed" && call == "{}":
		return "empty-call"
	}
	return ""
}

func ptr(s string) *string { return &s }

func readPrompt(raw []byte) (taken vecTaken, dropped string) {
	f := readObject(raw, 64<<10)
	f.oneOf("op", []string{"prompt", "note"})
	isNew := slices.ContainsFunc([]string{"tool", "salt", "allow", "call", "description"}, f.has)
	if isNew {
		f.keys("op channel id to name text tool salt allow", "call description")
	} else {
		f.keys("op channel id to name text", "")
	}
	need(f.match("channel", vecHomeRE) != "", "channel")
	need(f.match("id", idRE) != "", "id")
	need(f.match("to", anchorRE) != "", "to")
	name, _ := f.str("name")
	need(name != "", "name")
	dm, _ := f.str("text")
	need(strings.TrimSpace(dm) != "", "text")
	if !isNew {
		return vecTaken{}, ""
	}
	f.salt()
	allow := f.oneOf("allow", allows)
	dropped = textFault(f, allow)
	if dropped == "" && f.has("call") {
		call, _ := f.str("call")
		description, _ := f.str("description")
		taken.Call, taken.Description = &call, &description
	}
	if tool := f.match("tool", vecToolRE); tool != "" {
		taken.Tool = &tool
	} else if dropped == "" {
		dropped = "tool"
	}
	if dropped != "" {
		allow = "terminal"
	}
	taken.Allow = &allow
	return taken, dropped
}

func readNote(raw []byte) (closes bool, outcome *string) {
	f := readObject(raw, 64<<10)
	f.keys("op channel id text", "close outcome")
	if f.has("close") {
		need(json.Unmarshal(f["close"], &closes) == nil, "close")
	}
	if f.has("outcome") {
		o := f.oneOf("outcome", append([]string{"refused"}, ends...))
		need(closes == (o != "refused"), "outcome-close")
		outcome = &o
	}
	return closes, outcome
}

// message is one message as read: a text's fields, or an end with its outcome.
type message struct {
	part         int
	closed       bool
	outcome      *string
	f            fields
	size, border int64
	data         []byte
	exp          int64
}

func readSubject(subject string) (agent, id string, part int) {
	t := strings.Split(subject, ".")
	need(len(t) == 3 && t[0] == "prompt" && anchorRE.MatchString(strings.ReplaceAll(t[1], "~", ".")), "subject")
	p := strings.Split(t[2], "~")
	need(len(p) == 3 && vecAgentRE.MatchString(p[0]) && idRE.MatchString(p[1]) && (p[2] == "1" || p[2] == "2"), "subject")
	return p[0], p[1], int(p[2][0] - '0')
}

func (m *message) readText() {
	f := m.f
	f.keys("v kind parts salt allow asked size call_size data iat exp", "tool last")
	f.salt()
	need(!f.has("tool") || f.match("tool", vecToolRE) != "", "tool")
	allow := f.oneOf("allow", allows)
	f.number("asked")
	parts := f.number("parts")
	m.size, m.border = f.number("size"), f.number("call_size")
	need(m.size <= 4096, "text-size")
	need(m.border <= m.size, "call-size")
	need(m.border > 0 || m.size == 0, "empty-call")
	need(parts == 1 && m.size <= 2048 || parts == 2 && m.size > 2048, "parts")
	need(int64(m.part) <= parts, "part")
	m.data = f.bytes("data")
	want := min(m.size, 2048)
	if m.part == 2 {
		want = m.size - 2048
	}
	need(int64(len(m.data)) == want, "data-size")
	need(allow == "terminal" || f.has("tool"), "offer")
	need(allow != "signed" || m.size > 0, "offer")
	if f.has("last") {
		f.oneOf("last", []string{"refused"})
	}
}

func readMessage(subject string, raw []byte) message {
	_, _, part := readSubject(subject)
	m := message{part: part, f: readObject(raw, 4096)}
	need(m.f.has("v") && m.f.has("kind"), "keys")
	need(string(m.f["v"]) == "1", "version")
	if m.closed = m.f.oneOf("kind", []string{"text", "closed"}) == "closed"; m.closed {
		m.f.keys("v kind closed iat exp", "outcome")
		m.f.number("closed")
		if m.f.has("outcome") {
			m.outcome = ptr(m.f.oneOf("outcome", ends))
		}
	} else {
		m.readText()
	}
	iat := m.f.number("iat")
	m.exp = m.f.number("exp")
	need(iat < m.exp && m.exp <= iat+1800, "times")
	return m
}

type joined struct {
	State       string  `json:"state"`
	Signable    bool    `json:"signable"`
	Call        *string `json:"call"`
	Description *string `json:"description"`
	Last        *string `json:"last"`
	Outcome     *string `json:"outcome"`
}

// join is what the messages of one prompt, in the stream's order, are together.
func join(t *testing.T, list []vecBody, now int64) joined {
	t.Helper()
	var held []message // the newest of each part, in the stream's order
	for _, b := range list {
		var m message
		if ruleOf(func() { m = readMessage(b.Subject, b.raw(t)) }) != "ok" || m.exp <= now || now-b.Stored > 1800 {
			continue
		}
		held = append(slices.DeleteFunc(held, func(o message) bool { return o.part == m.part }), m)
	}
	for _, m := range slices.Backward(held) {
		if m.closed {
			return joined{State: "closed", Outcome: m.outcome}
		}
	}
	if len(held) == 0 {
		return joined{State: "none"}
	}
	slices.SortFunc(held, func(a, b message) int { return a.part - b.part })
	return joinTexts(held)
}

func joinTexts(held []message) joined {
	first := held[0].f
	if int64(len(held)) != first.number("parts") {
		return joined{State: "cut"}
	}
	var data []byte
	var last *string
	for _, m := range held {
		for _, k := range []string{"salt", "tool", "allow", "asked", "size", "call_size"} {
			if !bytes.Equal(m.f[k], first[k]) {
				return joined{State: "cut"}
			}
		}
		if s, ok := m.f.str("last"); ok {
			last = &s
		}
		data = append(data, m.data...)
	}
	if len(data) == 0 {
		return joined{State: "withheld"}
	}
	call, description := data[:held[0].border], data[held[0].border:]
	if !utf8.Valid(call) || !utf8.Valid(description) {
		return joined{State: "cut"}
	}
	allow, _ := first.str("allow")
	return joined{State: "whole", Signable: allow == "signed" && string(call) != "{}", Call: ptr(string(call)),
		Description: ptr(string(description)), Last: last}
}

func readVerdict(raw []byte) {
	f := readObject(raw, 8192)
	f.keys("v kind agent request behavior", "proof prompt_ref")
	need(string(f["v"]) == "1", "version")
	f.oneOf("kind", []string{"verdict"})
	need(f.match("agent", vecAgentRE) != "", "agent")
	need(f.match("request", idRE) != "", "request")
	allow := f.oneOf("behavior", []string{"allow", "deny"}) == "allow"
	need(f.has("proof") == allow, "proof")
	if allow {
		need(len(f.bytes("proof")) > 0, "proof")
	}
	need(!f.has("prompt_ref") || !allow && f.match("prompt_ref", hex64RE) != "", "prompt-ref")
}

func digestOf(salt []byte, call, description string) string {
	all := binary.BigEndian.AppendUint32(slices.Clone(salt), uint32(len(call)))
	sum := sha256.Sum256(append(append(all, call...), description...))
	return hex.EncodeToString(sum[:])
}

// same compares two values by their JSON, so a nil equals a nil and a text its like.
func same(t *testing.T, why string, got, want any) {
	t.Helper()
	g, err1 := json.Marshal(got)
	w, err2 := json.Marshal(want)
	if err1 != nil || err2 != nil || !bytes.Equal(g, w) {
		t.Errorf("%s:\n got %.300s\nwant %.300s", why, g, w)
	}
}

// --- the tests ----------------------------------------------------------------

func TestContractRequestsAreTakenAsTheVectorsSay(t *testing.T) {
	f := vectors(t)
	if len(f.Requests.Prompts) < 50 || len(f.Requests.Notes) < 10 {
		t.Fatalf("%d prompts, %d notes", len(f.Requests.Prompts), len(f.Requests.Notes))
	}
	for _, c := range f.Requests.Prompts {
		raw := c.raw(t)
		var taken vecTaken
		var dropped string
		same(t, c.Why, ruleOf(func() { taken, dropped = readPrompt(raw) }), c.Rule)
		same(t, c.Why, taken, c.Taken)
		same(t, c.Why, dropped, c.Dropped)
		if c.Digest != "" {
			same(t, c.Why, digestOf(readObject(raw, 64<<10).salt(), *taken.Call, *taken.Description), c.Digest)
		}
	}
	for _, c := range f.Requests.Notes {
		var closes bool
		var outcome *string
		same(t, c.Why, ruleOf(func() { closes, outcome = readNote(c.raw(t)) }), c.Rule)
		if c.Rule == "ok" {
			same(t, c.Why, []any{closes, outcome}, []any{c.Close, c.Outcome})
		}
	}
}

func TestContractMessagesAreJudgedAndPutTogetherAsTheVectorsSay(t *testing.T) {
	f := vectors(t)
	if len(f.Messages.Cases) < 60 || len(f.Joined.Cases) < 30 {
		t.Fatalf("%d messages, %d joined", len(f.Messages.Cases), len(f.Joined.Cases))
	}
	for _, c := range f.Messages.Cases {
		same(t, c.Why, ruleOf(func() { readMessage(c.Subject, c.raw(t)) }), c.Rule)
	}
	for _, c := range f.Joined.Cases {
		got := join(t, c.Messages, f.Joined.Now)
		same(t, c.Why, got, c.joined)
		if got.Call != nil {
			salt := readMessage(c.Messages[0].Subject, c.Messages[0].raw(t)).f.salt()
			same(t, c.Why, digestOf(salt, *got.Call, *got.Description), c.Digest)
		}
	}
}

// The bridge copies no verdict into a thread: today's reader of the console's answers takes none of them.
func TestContractVerdictsAreJudgedAndAreNoAnswers(t *testing.T) {
	f := vectors(t)
	if len(f.Verdicts.Cases) < 30 {
		t.Fatalf("%d verdicts", len(f.Verdicts.Cases))
	}
	for _, c := range f.Verdicts.Cases {
		raw := c.raw(t)
		same(t, c.Why, ruleOf(func() { readVerdict(raw) }), c.Rule)
		if _, reason := mirror.DecodeAnswer(raw); reason == "" {
			t.Errorf("%s: the bridge would note it as an answer", c.Why)
		}
	}
	for _, c := range f.PromptRefs.Cases {
		salt, err := base64.RawURLEncoding.Strict().DecodeString(c.Salt)
		if err != nil {
			t.Fatal(err)
		}
		sum := sha256.Sum256(append([]byte(f.PromptRefs.Prefix), salt...))
		same(t, c.Salt, hex.EncodeToString(sum[:]), c.Ref)
	}
}

func TestContractAPromptGoesFromTheRequestToTheMessages(t *testing.T) {
	f := vectors(t)
	if got := inbound.SenderToken(f.Chains.Owner); got != f.Chains.Token {
		t.Fatalf("the owner's token %q", got)
	}
	if len(f.Chains.Cases) != 2 {
		t.Fatalf("%d chains", len(f.Chains.Cases))
	}
	for _, c := range f.Chains.Cases {
		raw := c.Request.raw(t)
		taken, _ := readPrompt(raw)
		shown := join(t, c.Messages, f.Chains.Now)
		same(t, c.Why, []any{shown.Signable, shown.Call, shown.Description}, []any{true, taken.Call, taken.Description})
		same(t, c.Why, digestOf(readObject(raw, 64<<10).salt(), *shown.Call, *shown.Description), c.Digest)
		closes, outcome := readNote([]byte(c.Note))
		after := join(t, slices.Concat(c.Messages, c.Closed), f.Chains.Now)
		same(t, c.Why, after, joined{State: "closed", Outcome: outcome})
		if !closes {
			t.Errorf("%s: the note does not close the prompt", c.Why)
		}
	}
}

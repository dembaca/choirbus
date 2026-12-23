package permission

// The bridge's own code against the shared vectors (tests/vectors/permission-prompt.json) and the rules
// of RT-6.13 for a prompt with the new keys (ADR-022's amendment of 2026-12-23, points 4, 5 and 12).

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"maps"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mirror"
	"github.com/dembaca/choirbus/services/bridge/internal/presence"
)

const (
	vAgent   = "agent-a"
	vConsole = "https://console.example.org"
	vSalt    = "AAECAwQFBgcICQoLDA0ODw"
)

// vectorRig is a rig in the vectors' names: home projekt-x, owner ann.k (account "ann"), the trusted
// human bob.k (account "bob"), records and the console's address set, the clock at the vectors' time.
func vectorRig(t *testing.T) *rig {
	t.Helper()
	r := newRig(t)
	r.acc.owner = map[string]string{"ann.k": acct, "bob.k": other}
	r.acc.rec = map[string]inbound.Account{acct: {Account: acct, Anchor: "ann.k", Name: "ann"},
		other: {Account: other, Anchor: "bob.k", Name: "bob"}}
	r.acc.anchor = map[string]string{acct: "ann.k", other: "bob.k"}
	r.acc.proof = map[string]string{acct: "ann.k"}
	r.att.att = &presence.Attestation{Owner: "ann.k", Trusted: []string{"bob.k"}, Home: "projekt-x", HasHome: true}
	r.h.Homes = homes.Fixed("projekt-x")
	r.h.PromptsPrefix, r.h.Console = "prompt", vConsole
	r.now = time.Unix(1_800_000_000, 0)
	return r
}

// toBob lets bob's account prove its binding, for a prompt to the trusted human.
func (r *rig) toBob() {
	r.acc.proof = map[string]string{other: "bob.k"}
}

// vReq is a prompt in the vectors' names with the given extra keys.
func vReq(to string, extra map[string]any) string {
	m := map[string]any{"op": "prompt", "channel": "projekt-x", "id": rid, "to": to,
		"name": strings.Split(to, ".")[0], "text": "🔒 **Permission for `Bash`?** · id `abcde`"}
	for k, v := range extra {
		m[k] = v
	}
	b, _ := json.Marshal(m)
	return string(b)
}

func signedReq(call, description string) string {
	return vReq("ann.k", map[string]any{"tool": "Bash", "salt": vSalt, "allow": "signed",
		"call": call, "description": description})
}

func vNote(extra map[string]any) string {
	m := map[string]any{"op": "note", "channel": "projekt-x", "id": rid, "text": "✅ allowed by ann"}
	for k, v := range extra {
		m[k] = v
	}
	b, _ := json.Marshal(m)
	return string(b)
}

// texts is what was published on the prompt's text subjects, in order, as the vectors write them.
func (r *rig) texts(t *testing.T) []vecBody {
	t.Helper()
	r.pub.mu.Lock()
	defer r.pub.mu.Unlock()
	var out []vecBody
	for i, s := range r.pub.subj {
		if strings.HasPrefix(s, "prompt.ann~k."+vAgent+"~") {
			body := string(r.pub.data[i])
			out = append(out, vecBody{Subject: s, Body: &body, Stored: r.now.Unix()})
		}
	}
	return out
}

func (r *rig) dm(t *testing.T) string {
	t.Helper()
	if len(r.bridge.created) == 0 {
		t.Fatal("no DM")
	}
	return r.bridge.created[0].text
}

func (r *rig) must(t *testing.T, payload string) map[string]any {
	t.Helper()
	res, err := r.do(vAgent, payload)
	if err != nil {
		t.Fatalf("%s: %v", payload, err)
	}
	return res
}

func takenOf(o *offer) vecTaken {
	if o == nil {
		return vecTaken{}
	}
	v := vecTaken{Allow: ptr(o.allow), Call: o.call, Description: o.description}
	if o.tool != "" {
		v.Tool = ptr(o.tool)
	}
	return v
}

// RT-6.13: every request of the vectors is refused or taken by the bridge's own Piece as they say, its
// text handed on or dropped as they say, and the text messages it then writes read back, by the
// vectors' own reader, as that text: whole, or withheld when nothing is handed on.
func TestRT613ContractTheBridgeTakesTheRequestsAsTheVectorsSay(t *testing.T) {
	for _, c := range vectors(t).Requests.Prompts {
		r := vectorRig(t)
		_, err := r.do(vAgent, string(c.raw(t)))
		if (err == nil) != (c.Rule == "ok") {
			t.Errorf("%s: rule %s, error %v", c.Why, c.Rule, err)
			continue
		}
		if err != nil {
			continue
		}
		pr := r.h.open[key{vAgent, rid}]
		same(t, c.Why, takenOf(pr.offer), c.Taken)
		dropped := ""
		if pr.offer != nil {
			dropped = pr.offer.dropped
		}
		same(t, c.Why, dropped, c.Dropped)
		r.h.Publish(context.Background())
		r.textsReadAs(t, c.Why, c.Taken)
	}
}

// textsReadAs checks the text messages published against what the vectors say the bridge takes: each
// one passes their reader, and together they are that text, or withheld; none for an old request.
func (r *rig) textsReadAs(t *testing.T, why string, taken vecTaken) {
	t.Helper()
	msgs := r.texts(t)
	for _, m := range msgs {
		if rule := ruleOf(func() { readMessage(m.Subject, []byte(*m.Body)) }); rule != "ok" {
			t.Errorf("%s: the bridge wrote a message the vectors refuse (%s): %s", why, rule, *m.Body)
		}
	}
	want := joined{State: "none"}
	switch {
	case taken.Allow == nil:
	case taken.Call == nil:
		want = joined{State: "withheld"}
	default:
		want = joined{State: "whole", Signable: *taken.Allow == "signed" && *taken.Call != "{}",
			Call: taken.Call, Description: taken.Description}
	}
	same(t, why, join(t, msgs, r.now.Unix()), want)
}

// RT-6.13: the notes of the vectors are refused or taken as they say; a closing one overwrites the text
// with its outcome, a refused one leaves the prompt open with `last`.
func TestRT613ContractTheBridgeTakesTheNotesAsTheVectorsSay(t *testing.T) {
	for _, c := range vectors(t).Requests.Notes {
		r := vectorRig(t)
		r.must(t, signedReq(`{"command":"rm -rf build"}`, "Remove the build folder"))
		r.h.Publish(context.Background())
		_, err := r.do(vAgent, string(c.raw(t)))
		if (err == nil) != (c.Rule == "ok") {
			t.Errorf("%s: rule %s, error %v", c.Why, c.Rule, err)
			continue
		}
		if err != nil {
			continue
		}
		r.h.Publish(context.Background())
		got := join(t, r.texts(t), r.now.Unix())
		switch {
		case c.Close:
			same(t, c.Why, got, joined{State: "closed", Outcome: c.Outcome})
		case c.Outcome != nil:
			same(t, c.Why, []any{got.State, got.Last}, []any{"whole", ptr("refused")})
		default:
			same(t, c.Why, []any{got.State, got.Last}, []any{"whole", (*string)(nil)})
		}
	}
}

// RT-6.13: the two chains of the vectors, byte for byte: the request gives exactly their messages, the
// closing note exactly their closed ones.
func TestRT613ContractTheBridgeWritesTheChainsByteForByte(t *testing.T) {
	f := vectors(t)
	for _, c := range f.Chains.Cases {
		r := vectorRig(t)
		r.now = time.Unix(f.Chains.Now-60, 0)
		r.must(t, string(c.Request.raw(t)))
		r.h.Publish(context.Background())
		sameBodies(t, c.Why, r.texts(t), c.Messages)
		r.now = time.Unix(f.Chains.Now, 0)
		r.pub.subj, r.pub.data = nil, nil
		r.must(t, c.Note)
		r.h.Publish(context.Background())
		sameBodies(t, c.Why+", closed", r.texts(t), c.Closed)
	}
}

func sameBodies(t *testing.T, why string, got, want []vecBody) {
	t.Helper()
	if len(got) != len(want) {
		t.Fatalf("%s: %d messages, want %d", why, len(got), len(want))
	}
	for i := range got {
		same(t, why, []string{got[i].Subject, *got[i].Body}, []string{want[i].Subject, string(want[i].raw(t))})
	}
}

// RT-6.13: the text is split at exactly 2048 bytes: 2048 are one message, 2049 two, and 4096 two of
// 2048. The largest message the bridge can write, with a tool's name and an agent's of 128 characters,
// stays under the stream's 4096 bytes.
func TestRT613TheTextIsSplitAt2048Bytes(t *testing.T) {
	for _, n := range []int{2048, 2049, 4096} {
		r := vectorRig(t)
		call := `{"a":"` + strings.Repeat("x", n-len(`{"a":""}`)) + `"}`
		r.must(t, signedReq(call, ""))
		r.h.Publish(context.Background())
		msgs := r.texts(t)
		if want := partsOf(n); len(msgs) != want || want != 1+min(1, max(0, n-2048)) {
			t.Fatalf("%d bytes: %d messages", n, len(msgs))
		}
		got := join(t, msgs, r.now.Unix())
		if got.State != "whole" || *got.Call != call {
			t.Fatalf("%d bytes: %+v", n, got)
		}
	}
}

func TestRT613TheLargestMessageFits(t *testing.T) {
	r := vectorRig(t)
	agent := strings.Repeat("a", 128)
	r.h.Now = func() time.Time { return time.Unix(9_999_990_000, 0) }
	req := vReq("ann.k", map[string]any{"tool": strings.Repeat("t", 128), "salt": vSalt, "allow": "terminal",
		"call": strings.Repeat("x", 4096), "description": ""})
	if _, err := r.do(agent, req); err != nil {
		t.Fatal(err)
	}
	r.h.Publish(context.Background())
	r.pub.mu.Lock()
	defer r.pub.mu.Unlock()
	n := 0
	for i, s := range r.pub.subj {
		if strings.Contains(s, "~"+rid+"~") {
			n++
			if len(r.pub.data[i]) > 4096 || ruleOf(func() { readMessage(s, r.pub.data[i]) }) != "ok" {
				t.Fatalf("%d bytes: %s", len(r.pub.data[i]), r.pub.data[i])
			}
		}
	}
	if n != 2 {
		t.Fatalf("%d messages", n)
	}
}

// RT-6.13: a prompt to a trusted human who is not the owner gets neither text nor link: no text
// message, and a DM that says to allow it at the terminal, also when the host offered a signature.
func TestRT613ATrustedHumanWhoIsNotTheOwnerGetsNeitherTextNorLink(t *testing.T) {
	for _, allow := range []string{"signed", "plain", "terminal"} {
		r := vectorRig(t)
		r.toBob()
		r.must(t, vReq("bob.k", map[string]any{"tool": "Bash", "salt": vSalt, "allow": allow,
			"call": `{"command":"ls"}`, "description": "list"}))
		r.h.Publish(context.Background())
		dm := r.dm(t)
		if strings.Contains(dm, vConsole) || strings.Contains(dm, "console") {
			t.Fatalf("%s: a link: %q", allow, dm)
		}
		if allow != "plain" && !strings.Contains(dm, "answer at the terminal; a yes here does not count") {
			t.Fatalf("%s: %q", allow, dm)
		}
		for _, s := range r.pub.subj {
			if strings.Contains(s, "~"+rid+"~") {
				t.Fatalf("%s: a text message on %s", allow, s)
			}
		}
	}
}

// RT-6.13: closing overwrites every part written: by the note's outcome, without one when the note gives
// none, and with lapsed after 24 hours. The newest message of each part is then `closed`.
func TestRT613ClosingOverwritesEveryPartOfTheText(t *testing.T) {
	long := `{"a":"` + strings.Repeat("ü", 1200) + `"}`
	cases := []struct {
		why  string
		end  func(r *rig)
		want *string
	}{
		{"allowed", func(r *rig) { r.must(t, vNote(map[string]any{"close": true, "outcome": "allowed"})) }, ptr("allowed")},
		{"no outcome", func(r *rig) { r.must(t, vNote(map[string]any{"close": true})) }, nil},
		{"after 24 hours", func(r *rig) { r.now = r.now.Add(Lifetime) }, ptr("lapsed")},
	}
	for _, c := range cases {
		r := vectorRig(t)
		r.must(t, signedReq(long, "a long one"))
		r.h.Publish(context.Background())
		if n := len(r.texts(t)); n != 2 {
			t.Fatalf("%s: %d parts", c.why, n)
		}
		c.end(r)
		r.h.Publish(context.Background())
		r.everyPartClosed(t, c.why, c.want)
	}
}

// everyPartClosed checks that the newest message of both parts is `closed` with outcome, and that
// nothing is written again.
func (r *rig) everyPartClosed(t *testing.T, why string, outcome *string) {
	t.Helper()
	all := r.texts(t)
	latest := map[string]string{}
	for _, m := range all {
		latest[m.Subject] = *m.Body
	}
	if len(latest) != 2 {
		t.Fatalf("%s: %v", why, latest)
	}
	for s, body := range latest {
		m := readMessage(s, []byte(body))
		same(t, why, []any{m.closed, m.outcome, strings.Contains(body, "data")}, []any{true, outcome, false})
	}
	same(t, why, join(t, all, r.now.Unix()), joined{State: "closed", Outcome: outcome})
	if len(r.h.closing) != 0 {
		t.Fatalf("%s: a closing kept after it was written", why)
	}
	n := len(r.pub.subj)
	r.now = r.now.Add(RefreshEvery)
	r.h.Publish(context.Background())
	for _, s := range r.pub.subj[n:] {
		if strings.Contains(s, "~"+rid+"~") {
			t.Fatalf("%s: written again on %s", why, s)
		}
	}
}

// RT-6.13: the text messages are written again every 10 minutes while the prompt is open, each valid
// 30 minutes.
func TestRT613TheTextIsRewrittenEveryTenMinutes(t *testing.T) {
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	r.h.Publish(context.Background())
	r.now = r.now.Add(RefreshEvery - time.Second)
	r.h.Publish(context.Background())
	if n := len(r.texts(t)); n != 1 {
		t.Fatalf("%d writes before ten minutes", n)
	}
	r.now = r.now.Add(time.Second)
	r.h.Publish(context.Background())
	msgs := r.texts(t)
	if len(msgs) != 2 {
		t.Fatalf("%d writes", len(msgs))
	}
	m := readMessage(msgs[1].Subject, []byte(*msgs[1].Body))
	if iat := m.f.number("iat"); iat != r.now.Unix() || m.exp != iat+int64(RecordTTL.Seconds()) {
		t.Fatalf("%s", *msgs[1].Body)
	}
}

// RT-6.13: a request without the new keys is taken exactly as before: the host's text alone in the
// DM, no line of the bridge's, no link and no text message; its note posts as before.
func TestRT613AnOldRequestWorksUnchanged(t *testing.T) {
	r := vectorRig(t)
	text := "🔒 **Permission for `Bash`?** · id `abcde`\n\nReply `yes abcde` or `no abcde`."
	r.must(t, vReq("ann.k", map[string]any{"text": text}))
	if dm := r.dm(t); dm != "From agent `"+vAgent+"`:\n\n"+text {
		t.Fatalf("%q", dm)
	}
	r.h.Publish(context.Background())
	if !slices.Equal(r.pub.subj, []string{"prompt.ann~k." + vAgent}) {
		t.Fatalf("published %v", r.pub.subj)
	}
	if res := r.must(t, vNote(map[string]any{"close": true})); res["posted"] != true || len(r.h.open) != 0 {
		t.Fatalf("%v", res)
	}
	r.h.Publish(context.Background())
	if len(r.texts(t)) != 0 {
		t.Fatal("text messages after an old prompt closed")
	}
}

// RT-6.13: the first refused signature posts one line under the prompt, a repeated one posts none and
// only renews the text messages with `last`.
func TestRT613ARepeatedRefusedNotePostsOneLine(t *testing.T) {
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	r.h.Publish(context.Background())
	refused := vNote(map[string]any{"outcome": "refused", "text": "A signature was refused."})
	if res := r.must(t, refused); res["posted"] != true {
		t.Fatalf("%v", res)
	}
	r.h.Publish(context.Background())
	if res := r.must(t, refused); res["posted"] != false {
		t.Fatalf("%v", res)
	}
	r.h.Publish(context.Background())
	if n := len(r.bridge.created); n != 2 {
		t.Fatalf("%d posts: %+v", n, r.bridge.created)
	}
	if got := join(t, r.texts(t), r.now.Unix()); asJSON(t, []any{got.State, got.Last}) != `["whole","refused"]` {
		t.Fatalf("%+v", got)
	}
	if len(r.h.open) != 1 {
		t.Fatal("a refused signature closed the prompt")
	}
}

// The coordinator's rule 1: an "Allow" without a valid signature never counts. The bridge has no way to
// make one count, at every level of "Signed approvals": it carries no verdict (mirror's
// TestRT613AVerdictIsSkippedSilentlyAndCarriedNowhere), and no line of its own invites a yes in the
// DM unless the host said `plain`, with or without a console, to the owner or not.
func TestRT613RuleNoLineSaysADMYesCountsUnlessPlain(t *testing.T) {
	for _, allow := range []string{"signed", "terminal", "plain"} {
		for _, console := range []string{vConsole, ""} {
			r := vectorRig(t)
			r.h.Console = console
			r.must(t, vReq("ann.k", map[string]any{"tool": "Bash", "salt": vSalt, "allow": allow,
				"call": `{"command":"ls"}`, "description": "list"}))
			dm := r.dm(t)
			invites := strings.Contains(dm, "yes "+rid) || strings.Contains(dm, "👍")
			if invites != (allow == "plain") {
				t.Fatalf("%s, console %q: %q", allow, console, dm)
			}
			says := strings.Contains(dm, "a yes here does not count") || strings.Contains(dm, "sign in the console")
			if says == (allow == "plain") {
				t.Fatalf("%s: %q", allow, dm)
			}
		}
	}
}

// The coordinator's rule 2: in doubt only the terminal. `signed` without a console address gets the
// terminal's line; with one, the link to sign, and a note that the console shows the whole call where
// the DM shows a size. An unknown allow and a bad salt refuse the request; a call without a
// description, a null tool, call or description fall back to terminal with the DM still out.
func TestRT613RuleInDoubtOnlyTheTerminal(t *testing.T) {
	r := vectorRig(t)
	r.h.Console = ""
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	want := terminalLine
	if dm := r.dm(t); !strings.HasSuffix(dm, "\n\n"+want) {
		t.Fatalf("%q", dm)
	}
	r = vectorRig(t)
	r.must(t, vReq("ann.k", map[string]any{"text": "Write ‹1234 chars›", "tool": "Write", "salt": vSalt,
		"allow": "signed", "call": `{"a":"b"}`, "description": "d"}))
	link := vConsole + "/?agent=" + vAgent + "&prompt=" + rid + "&view=asks"
	if dm := r.dm(t); !strings.HasSuffix(dm, "To allow it, sign in the console: "+link+
		", or answer at the terminal. To deny it: `no abcde` or 👎 here. The console shows the whole call.") {
		t.Fatalf("%q", dm)
	}
}

const terminalLine = "To allow it, answer at the terminal; a yes here does not count. To deny it: `no abcde` or 👎 here."

// The coordinator's rule 2, the refusals: an unknown allow, a bad salt and the new keys apart refuse
// the request, and nothing is posted.
func TestRT613RuleInDoubtTheRequestIsRefused(t *testing.T) {
	for why, extra := range map[string]map[string]any{
		"an unknown allow":     {"tool": "Bash", "salt": vSalt, "allow": "always"},
		"a salt of 15 bytes":   {"tool": "Bash", "salt": "AAECAwQFBgcICQoLDA0O", "allow": "terminal"},
		"a salt not a text":    {"tool": "Bash", "salt": 7, "allow": "terminal"},
		"salt without tool":    {"salt": vSalt, "allow": "terminal"},
		"outcome on a prompt":  {"tool": "Bash", "salt": vSalt, "allow": "terminal", "outcome": "allowed"},
		"close null on prompt": {"close": nil},
	} {
		r := vectorRig(t)
		if _, err := r.do(vAgent, vReq("ann.k", extra)); err == nil || len(r.bridge.created) != 0 {
			t.Fatalf("%s: taken", why)
		}
	}
}

// The coordinator's rule 2, the fallbacks: a call without a description and a null call or description
// make the prompt terminal with the DM still out and the text withheld; a null tool makes it terminal
// with the text handed on without a tool.
func TestRT613RuleInDoubtTheTerminalAnswers(t *testing.T) {
	for why, extra := range map[string]map[string]any{
		"call without description": {"tool": "Bash", "salt": vSalt, "allow": "signed", "call": "{}"},
		"null as the call":         {"tool": "Bash", "salt": vSalt, "allow": "signed", "call": nil, "description": "d"},
		"null as the description":  {"tool": "Bash", "salt": vSalt, "allow": "signed", "call": "{\"a\":1}", "description": nil},
	} {
		r := vectorRig(t)
		r.must(t, vReq("ann.k", extra))
		r.terminalWith(t, why, "", "withheld")
	}
	// a null tool is a name outside the form: terminal, the console gets the text without a tool
	r := vectorRig(t)
	r.must(t, vReq("ann.k", map[string]any{"tool": nil, "salt": vSalt, "allow": "signed", "call": `{"a":1}`, "description": "d"}))
	r.terminalWith(t, "null as the tool", "tool", "whole")
	if strings.Contains(*r.texts(t)[0].Body, `"tool"`) {
		t.Fatalf("a tool: %s", *r.texts(t)[0].Body)
	}
}

// terminalWith checks a prompt taken as terminal: the reason (dropped, "" for any), the DM's terminal
// line, and the state its text messages read as, never one with a button.
func (r *rig) terminalWith(t *testing.T, why, dropped, state string) {
	t.Helper()
	o := r.h.open[key{vAgent, rid}].offer
	if dropped == "" {
		dropped = o.dropped
	}
	same(t, why, []any{o.allow, o.dropped, strings.HasSuffix(r.dm(t), terminalLine)}, []any{"terminal", dropped, true})
	r.h.Publish(context.Background())
	got := join(t, r.texts(t), r.now.Unix())
	same(t, why, []any{got.State, got.Signable}, []any{state, false})
}

// The coordinator's rule 3: the old "Deny". The bridge's messages carry only the contract's keys, with
// no time of the bridge's own beside `asked`, `iat` and `exp` (and `closed`); a deny's prompt_ref
// never passes the bridge, which skips every verdict (mirror's test of the same rule).
func TestRT613RuleTheBridgeAddsNoTimeOfItsOwn(t *testing.T) {
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	r.h.Publish(context.Background())
	r.must(t, vNote(map[string]any{"close": true, "outcome": "denied"}))
	r.h.Publish(context.Background())
	msgs := r.texts(t)
	want := [][]string{
		{"v", "kind", "parts", "salt", "tool", "allow", "asked", "size", "call_size", "data", "iat", "exp"},
		{"v", "kind", "outcome", "closed", "iat", "exp"},
	}
	for i, m := range msgs {
		dec := json.NewDecoder(strings.NewReader(*m.Body))
		_, _ = dec.Token()
		var keys []string
		for dec.More() {
			k, _ := dec.Token()
			keys = append(keys, k.(string))
			var v json.RawMessage
			_ = dec.Decode(&v)
		}
		if !slices.Equal(keys, want[i]) || strings.Contains(*m.Body, "prompt_ref") {
			t.Fatalf("%v", keys)
		}
	}
}

// The coordinator's rules for the reader: a key twice at any depth refuses the request and the note;
// a note with close null, an empty or wrong-typed text, a bad id or an unknown op is refused.
func TestRT613NotesAndRequestsAreReadStrictly(t *testing.T) {
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	bad := map[string]string{
		"close null":            vNote(map[string]any{"close": nil}),
		"empty text":            vNote(map[string]any{"text": " ", "close": true}),
		"text a number":         vNote(map[string]any{"text": 7, "close": true}),
		"text null":             vNote(map[string]any{"text": nil, "close": true}),
		"bad id":                vNote(map[string]any{"id": "abcdl", "close": true}),
		"unknown op":            vNote(map[string]any{"op": "ask", "close": true}),
		"a key twice":           strings.Replace(vNote(map[string]any{"close": true}), `"op":"note"`, `"op":"note","op":"note"`, 1),
		"a key twice, deep":     strings.Replace(vNote(map[string]any{"close": true}), `"op":"note"`, `"op":"note","x":{"a":1,"a":1}`, 1),
		"a key twice in array":  strings.Replace(vNote(map[string]any{"close": true}), `"op":"note"`, `"op":"note","outcome":[{"a":1,"a":1}]`, 1),
		"prompt key twice deep": strings.Replace(signedReq("{}", "d"), `"description":"d"`, `"description":{"a":{"b":1,"b":2}}`, 1),
	}
	for why, body := range bad {
		if _, err := r.do(vAgent, body); err == nil {
			t.Fatalf("%s: taken", why)
		}
	}
	if len(r.h.open) != 1 || len(r.bridge.created) != 1 {
		t.Fatal("a refused note acted")
	}
	if !distinctKeys(json.RawMessage(`{"a":[{"b":1},{"b":2}],"c":{"b":1}}`)) {
		t.Fatal("the same key in two objects is no duplicate")
	}
}

// The coordinator's rule 4: the line logged for a dropped text names the reason, never the call, the
// description or the salt.
func TestRT613TheLogLineForADroppedTextHoldsNoText(t *testing.T) {
	var log bytes.Buffer
	r := vectorRig(t)
	r.h.Log = slog.New(slog.NewTextHandler(&log, nil))
	r.must(t, vReq("ann.k", map[string]any{"tool": "Bash", "salt": vSalt, "allow": "signed",
		"call": `{"command":"cat secretcall"}`}))
	r.must(t, vNote(map[string]any{"close": true}))
	r2 := vectorRig(t)
	r2.h.Log = r.h.Log
	r2.must(t, signedReq("", "secretdescription"))
	out := log.String()
	reasons := []bool{strings.Count(out, "reason=") == 2, strings.Contains(out, "reason=pair"), strings.Contains(out, "reason=empty-call")}
	if slices.Contains(reasons, false) {
		t.Fatalf("%q", out)
	}
	for _, s := range []string{"secretcall", "secretdescription", vSalt} {
		if strings.Contains(out, s) {
			t.Fatalf("the log holds %q: %q", s, out)
		}
	}
}

// RT-6.13: after each case of the vectors' outcomes, what the bridge's own code writes for the host's
// note reads as the page's row: closed with the note's outcome (or none), or open with `last`.
func TestRT613ContractTheBridgeWritesWhatEachOutcomeSays(t *testing.T) {
	for _, c := range vectors(t).Outcomes.Cases {
		if c.Note == nil || c.When == "The bridge restarts" { // that one has forgotten the prompt
			continue
		}
		r := vectorRig(t)
		r.must(t, signedReq(`{"command":"rm -rf build"}`, "Remove the build folder"))
		r.h.Publish(context.Background())
		note := map[string]any{"text": "x"}
		maps.Copy(note, c.Note)
		r.must(t, vNote(note))
		r.h.Publish(context.Background())
		got := join(t, r.texts(t), r.now.Unix())
		state := map[string]string{"whole": "open", "closed": "closed"}[got.State]
		same(t, c.When, []any{&state, got.Last, got.Outcome}, []any{c.Page.State, c.Page.Last, c.Page.Outcome})
	}
}

// RT-6.13: every no of the vectors' denies, whatever the host makes of its prompt_ref, is a verdict the
// bridge skips: it never carries, judges or changes one.
func TestRT613ContractTheBridgeSkipsEveryDeny(t *testing.T) {
	cases := vectors(t).PromptRefs.Denies.Cases
	if len(cases) == 0 {
		t.Fatal("no denies")
	}
	for _, c := range cases {
		if _, reason := mirror.DecodeAnswer(c.raw(t)); reason != mirror.ReasonVerdict {
			t.Errorf("%s: %q", c.Why, reason)
		}
	}
}

package permission

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"
)

const doubtReq = `{"op":"doubt","channel":"projekt-x","id":"abcde"}`

const doubtSubject = "prompt.ann~k." + vAgent + "~" + rid + "~doubt"

// doubts is the bodies published on the prompt's doubt subject.
func (r *rig) doubts() []string {
	r.pub.mu.Lock()
	defer r.pub.mu.Unlock()
	var out []string
	for i, s := range r.pub.subj {
		if s == doubtSubject {
			out = append(out, string(r.pub.data[i]))
		}
	}
	return out
}

func (r *rig) publishAt(d time.Duration) {
	r.now = r.now.Add(d)
	r.h.Publish(context.Background())
}

// openInDoubt is a rig with one prompt to the owner, published, and then said to be in doubt.
func openInDoubt(t *testing.T) *rig {
	t.Helper()
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	r.publishAt(0)
	r.now = r.now.Add(time.Minute)
	r.must(t, doubtReq)
	r.publishAt(0)
	return r
}

// RT-6.13: the doubt message is the vectors' own, and the prompt stays open with no line in the DM.
func TestRT613ContractTheBridgeWritesTheDoubtAsTheVectorsSay(t *testing.T) {
	want := vectors(t).Doubts.Cases[0]
	r := openInDoubt(t)
	got := r.doubts()
	if want.Rule != "ok" || len(got) != 1 {
		t.Fatalf("%s: %v", want.Rule, got)
	}
	same(t, want.Why, []string{doubtSubject, got[0]}, []string{want.Subject, *want.Body})
	if len(r.h.open) != 1 || len(r.bridge.created) != 1 {
		t.Fatalf("open %d, posts %d", len(r.h.open), len(r.bridge.created))
	}
}

// RT-6.13: `asked` is the one of the text messages and of the record, however late the doubt comes.
func TestRT613TheDoubtNamesTheTextsAsked(t *testing.T) {
	r := openInDoubt(t)
	var d doubtMsg
	if err := json.Unmarshal([]byte(r.doubts()[0]), &d); err != nil {
		t.Fatal(err)
	}
	text := r.texts(t)[0]
	asked := readMessage(text.Subject, []byte(*text.Body)).f.number("asked")
	var rec record
	for i, s := range r.pub.subj {
		if s == "prompt.ann~k."+vAgent {
			if err := json.Unmarshal(r.pub.data[i], &rec); err != nil {
				t.Fatal(err)
			}
		}
	}
	if d.Asked != asked || d.Asked != rec.Prompts[0].Asked || d.Asked == d.IAT {
		t.Fatalf("doubt %+v, text %d, record %+v", d, asked, rec.Prompts)
	}
}

// RT-6.13: written again every ten minutes while open, a repeated word writes nothing new.
func TestRT613TheDoubtIsRewrittenWhileOpen(t *testing.T) {
	r := openInDoubt(t)
	r.must(t, doubtReq)
	r.publishAt(RefreshEvery - time.Second)
	if n := len(r.doubts()); n != 1 {
		t.Fatalf("%d writes before ten minutes", n)
	}
	r.publishAt(time.Second)
	got := r.doubts()
	if len(got) != 2 || !strings.Contains(got[1], `"iat":1800000660,"exp":1800002460`) {
		t.Fatalf("%v", got)
	}
}

// RT-6.13: once the prompt is closed no doubt goes out, none is written again, and a late word is
// refused. Also a doubt that was not published yet.
func TestRT613NoDoubtAfterClosing(t *testing.T) {
	ends := map[string]func(t *testing.T, r *rig){
		"a closing note": func(t *testing.T, r *rig) { r.must(t, vNote(map[string]any{"close": true})) },
		"after 24 hours": func(_ *testing.T, r *rig) { r.now = r.now.Add(Lifetime) },
	}
	for why, end := range ends {
		for _, published := range []bool{true, false} {
			r := vectorRig(t)
			r.must(t, signedReq(`{"command":"ls"}`, "list"))
			r.must(t, doubtReq)
			want := 0
			if published {
				r.publishAt(0)
				want = 1
			}
			end(t, r)
			r.publishAt(0)
			r.publishAt(RefreshEvery)
			if n := len(r.doubts()); n != want {
				t.Fatalf("%s, published %v: %d doubts", why, published, n)
			}
			if _, err := r.do(vAgent, doubtReq); err == nil {
				t.Fatalf("%s: a doubt about a closed prompt", why)
			}
		}
	}
}

// RT-6.13: only a prompt that went to the owner is in doubt for the console.
func TestRT613NoDoubtForATrustedHumanWhoIsNotTheOwner(t *testing.T) {
	r := vectorRig(t)
	r.toBob()
	r.must(t, vReq("bob.k", nil))
	r.must(t, doubtReq)
	r.publishAt(0)
	for _, s := range r.pub.subj {
		if strings.HasSuffix(s, "~doubt") {
			t.Fatalf("published %s", s)
		}
	}
}

// RT-6.13: a doubt is op, channel and id, for this agent's own open prompt in this home.
func TestRT613ADoubtIsReadStrictly(t *testing.T) {
	r := vectorRig(t)
	r.must(t, signedReq(`{"command":"ls"}`, "list"))
	for _, extra := range []string{`"text":"x"`, `"close":true`, `"to":"ann.k"`, `"outcome":"allowed"`, `"tool":"Bash"`} {
		if _, err := r.do(vAgent, strings.TrimSuffix(doubtReq, "}")+","+extra+"}"); err == nil {
			t.Fatalf("taken with %s", extra)
		}
	}
	for agent, req := range map[string]string{
		"another": doubtReq, vAgent: strings.Replace(doubtReq, rid, "fghij", 1),
	} {
		if _, err := r.do(agent, req); err == nil {
			t.Fatalf("taken: %s %s", agent, req)
		}
	}
	r.publishAt(0)
	if n := len(r.doubts()); n != 0 {
		t.Fatalf("%d doubts", n)
	}
}

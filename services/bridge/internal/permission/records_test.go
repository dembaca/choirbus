package permission

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
)

// published decodes the last record published on subject, "" for none.
func (r *rig) lastRecord(t *testing.T, subject string) (record, bool) {
	t.Helper()
	r.pub.mu.Lock()
	defer r.pub.mu.Unlock()
	for i := len(r.pub.subj) - 1; i >= 0; i-- {
		if r.pub.subj[i] == subject {
			var rec record
			if err := json.Unmarshal(r.pub.data[i], &rec); err != nil {
				t.Fatal(err)
			}
			return rec, true
		}
	}
	return record{}, false
}

// RT-6.43: a relayed prompt appears on <prompt>.<owner>.<agent> as open, with the DM text cut; after the
// agent closes it, as answered; a record with nothing left is published once more, empty.
func TestRT643PromptRecordFollowsThePrompt(t *testing.T) {
	r := newRig(t)
	r.h.PromptsPrefix = "prompt"
	ctx := context.Background()
	if _, err := r.do("a", prompt10(rid, "alice", "alice", strings.Repeat("x", MaxShownText+50))); err != nil {
		t.Fatal(err)
	}
	r.h.Publish(ctx)
	rec, ok := r.lastRecord(t, "prompt.alice.a")
	if !ok || len(rec.Prompts) != 1 {
		t.Fatalf("no record: %+v", rec)
	}
	p := rec.Prompts[0]
	if p.ID != rid || p.State != "open" || !p.Cut || len([]rune(p.Text)) != MaxShownText || rec.EXP-rec.IAT != int64(RecordTTL.Seconds()) {
		t.Fatalf("record: %+v", rec)
	}
	// unchanged and not due: nothing more is published
	n := len(r.pub.subj)
	r.h.Publish(ctx)
	if len(r.pub.subj) != n {
		t.Fatal("published again without a change")
	}
	// due again after RefreshEvery
	r.now = r.now.Add(RefreshEvery)
	r.h.Publish(ctx)
	if len(r.pub.subj) != n+1 {
		t.Fatal("no refresh")
	}
	if _, err := r.do("a", note10(rid, "bye", true)); err != nil {
		t.Fatal(err)
	}
	r.h.Publish(ctx)
	rec, _ = r.lastRecord(t, "prompt.alice.a")
	if len(rec.Prompts) != 1 || rec.Prompts[0].State != "answered" || rec.Prompts[0].Closed == 0 {
		t.Fatalf("closed: %+v", rec)
	}
	r.now = r.now.Add(RecordKeep)
	r.h.Publish(ctx)
	rec, _ = r.lastRecord(t, "prompt.alice.a")
	if len(rec.Prompts) != 0 {
		t.Fatalf("not empty after the keep time: %+v", rec)
	}
	if len(r.h.recs) != 0 {
		t.Fatal("state kept for an empty record")
	}
}

// RT-6.43: a prompt that went to a trusted human other than the owner is never on the record, and
// without a prefix nothing is written.
func TestRT643PromptRecordIsTheOwnersAlone(t *testing.T) {
	r := newRig(t)
	r.h.PromptsPrefix = "prompt"
	r.acc.owner["bob"] = "acct-bob"
	r.acc.rec["acct-bob"] = inbound.Account{Account: "acct-bob", Anchor: "bob", Name: "Bob"}
	r.acc.anchor["acct-bob"] = "bob"
	r.acc.proof["acct-bob"] = "bob"
	if _, err := r.do("a", prompt10(rid, "bob", "Bob", "x")); err != nil {
		t.Fatalf("the prompt to the trusted human must be relayed: %v", err)
	}
	if len(r.h.open) != 1 {
		t.Fatal("not open")
	}
	r.h.Publish(context.Background())
	if len(r.pub.subj) != 0 {
		t.Fatalf("a record for a prompt that went to a trusted human, not the owner: %v", r.pub.subj)
	}
	off := newRig(t)
	if _, err := off.do("a", prompt10(rid, "alice", "alice", "x")); err != nil {
		t.Fatal(err)
	}
	off.h.Publish(context.Background())
	if len(off.pub.subj) != 0 {
		t.Fatalf("records written without a prefix: %v", off.pub.subj)
	}
}

// RT-6.43: an expired prompt is listed as expired; the record stays within its byte bound and counts
// what it leaves out.
func TestRT643PromptRecordExpiryAndBounds(t *testing.T) {
	r := newRig(t)
	r.h.PromptsPrefix = "prompt"
	ctx := context.Background()
	ids := []string{"abcde", "abcdf", "abcdg", "abcdh", "abcdi", "abcdj", "abcdk", "abcdm"}
	for i, id := range ids {
		if _, err := r.do("a", prompt10(id, "alice", "alice", strings.Repeat("y", 480))); err != nil {
			t.Fatal(err)
		}
		r.now = r.now.Add(time.Duration(i+1) * 15 * time.Second)
	}
	r.h.Publish(ctx)
	rec, _ := r.lastRecord(t, "prompt.alice.a")
	last := r.pub.data[len(r.pub.data)-1]
	if len(last) > maxRecord+400 || len(rec.Prompts)+rec.More != len(ids) || rec.More == 0 {
		t.Fatalf("bounds: %d bytes, %d listed, more %d", len(last), len(rec.Prompts), rec.More)
	}
	if rec.Prompts[0].ID != "abcdm" {
		t.Fatalf("newest first: %s", rec.Prompts[0].ID)
	}
	r.now = r.now.Add(Lifetime)
	r.h.Publish(ctx)
	rec, _ = r.lastRecord(t, "prompt.alice.a")
	for _, p := range rec.Prompts {
		if p.State != "expired" {
			t.Fatalf("state %s", p.State)
		}
	}
}

// RT-6.43: the record keeps the text the DM shows (mentions defused), not the agent's raw text.
func TestRT643PromptRecordKeepsTheDefusedDMText(t *testing.T) {
	r := newRig(t)
	r.h.PromptsPrefix = "prompt"
	if _, err := r.do("a", prompt10(rid, "alice", "alice", "run for @channel and @here")); err != nil {
		t.Fatal(err)
	}
	r.h.Publish(context.Background())
	rec, ok := r.lastRecord(t, "prompt.alice.a")
	if !ok || len(rec.Prompts) != 1 {
		t.Fatalf("no record: %+v", rec)
	}
	if got := rec.Prompts[0].Text; strings.Contains(got, "@channel") || strings.Contains(got, "@here") {
		t.Fatalf("raw mentions in the record: %q", got)
	}
}

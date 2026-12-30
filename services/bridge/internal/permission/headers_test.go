package permission

import (
	"context"
	"encoding/json"
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/inbound"
	"github.com/dembaca/choirbus/services/bridge/internal/mm"
	"github.com/dembaca/choirbus/services/bridge/internal/requests"
)

// RT-6.13 step 7: the answer to a prompt's request names the prompt post's
// Mattermost time in the header Cb-Prompt-Written, never in the body; when the
// bridge did not read that time it sends none.
func TestRT613ThePromptsAnswerCarriesThePostsMattermostTimeInAHeader(t *testing.T) {
	ask := func(r *rig) requests.Reply {
		t.Helper()
		rep, err := r.h.Piece(context.Background(), "coder", requests.Request{V: 1, Kind: "permission",
			Payload: json.RawMessage(prompt10(rid, "alice", "alice", "Bash: ls"))})
		if err != nil || len(rep) != 1 {
			t.Fatalf("%v %v", rep, err)
		}
		var body map[string]any
		if err := json.Unmarshal(rep[0].Result, &body); err != nil || len(body) != 2 {
			t.Fatalf("the body: %s %v", rep[0].Result, err)
		}
		return rep[0]
	}
	r := newRig(t)
	if got := ask(r).Header.Get(inbound.HeaderPromptWritten); got != "1000" {
		t.Fatalf("%s: %q", inbound.HeaderPromptWritten, got)
	}
	r = newRig(t)
	r.bridge.failByID = context.DeadlineExceeded
	if h := ask(r).Header; len(h) != 0 {
		t.Fatalf("a time that was not read went out: %v", h)
	}
}

// RT-6.13 step 7: a carried post names its Mattermost create_at in the header
// Cb-Written, an edited one (a no) its edit_at in Cb-Edited too; a reaction
// carries neither.
func TestRT613ACarriedAnswerCarriesItsMattermostTimesInHeaders(t *testing.T) {
	r := opened(t)
	r.bridge.posts = []mm.Post{
		{ID: promptPost, UserID: "bot", CreateAt: 1000, Reactions: []mm.Reaction{{UserID: acct, EmojiName: "-1"}}},
		{ID: "p-no", UserID: acct, CreateAt: 1001, EditAt: 1500, Message: "no abcde"},
		{ID: "p-yes", UserID: acct, CreateAt: 1002, Message: "yes abcde"},
	}
	r.poll()
	r.pub.mu.Lock()
	defer r.pub.mu.Unlock()
	if len(r.pub.data) != 3 {
		t.Fatalf("carried %v", r.pub.subj)
	}
	for i, d := range r.pub.data {
		m, h := decode(t, d), r.pub.hdr[i]
		switch m["mm"] {
		case promptPost:
			if len(h) != 0 {
				t.Fatalf("a reaction with headers: %v", h)
			}
		case "p-no":
			if h.Get(inbound.HeaderWritten) != "1001" || h.Get(inbound.HeaderEdited) != "1500" {
				t.Fatalf("the edited no: %v", h)
			}
		case "p-yes":
			if h.Get(inbound.HeaderWritten) != "1002" || h.Get(inbound.HeaderEdited) != "" {
				t.Fatalf("the yes: %v", h)
			}
		default:
			t.Fatalf("carried %v", m)
		}
	}
}

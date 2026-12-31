package inbound

import (
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/mmws"
)

// TestAReactionIsRefusedBeforeItIsCounted pins whose reaction is taken, whose
// is refused, and in which order the refusals come: the shape of the ids and
// the emoji first, then the bridge's own, then the account - gone is a drop, an
// error is not - then a bot's, and only then the seen check.
//
// #1892.
func TestAReactionIsRefusedBeforeItIsCounted(t *testing.T) {
	r := newRig(t, nil)
	r.connect(1)
	r.none(t) // the catch-up is read: what follows is live
	base := now()
	for _, tc := range []struct {
		name  string
		post  string
		user  string
		emoji string
	}{
		{"a malformed post id", "x", bobID, "+1"},
		{"a malformed sender", pid(1), "x", "+1"},
		{"a malformed emoji", pid(1), bobID, "no:such"},
		{"the bridge's own", pid(1), botID, "+1"},
		{"another bot's", pid(1), otherID, "+1"},
		{"no such account", pid(1), pid(7), "+1"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r.send(&mmws.Reaction{PostID: tc.post, UserID: tc.user, ChannelID: cid,
				EmojiName: tc.emoji, CreateAt: base + 1, Added: true})
			r.none(t)
		})
	}

	// and a reaction that passes all of them is counted once per kind
	r.send(&mmws.Reaction{PostID: pid(1), UserID: bobID, ChannelID: cid, EmojiName: "+1",
		CreateAt: base + 2, Added: true})
	if _, body := r.next(t); body["kind"] != "reaction" {
		t.Fatalf("the one reaction that is taken: %v", body)
	}
	r.send(&mmws.Reaction{PostID: pid(1), UserID: bobID, ChannelID: cid, EmojiName: "+1",
		CreateAt: base + 3, Added: true})
	r.none(t)
}

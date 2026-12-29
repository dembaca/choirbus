package permission

import (
	"fmt"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// RT-6.67 step 7: Claims is the poll's own predicate. What the open prompt takes as
// its answer the poll carries once, and Claims says so for the person-DM reader,
// which leaves exactly those posts; everything else in the DM is the reader's.
// Each post is carried by one path: an answer once by the poll, never by the reader.
// A yes from an edited post Claims takes beyond that, and nobody carries it
// (TestRT667AnEditedYesIsClaimedWithOrWithoutAPromptAnEditedNoOnlyAsAnAnswer).
func TestRT667ClaimsIsThePollsPredicate(t *testing.T) {
	r := opened(t)
	dm := "dm-" + acct
	posts := []mm.Post{
		{ID: promptPost, UserID: "bot", CreateAt: 1000},
		{ID: "p-top", UserID: acct, ChannelID: dm, CreateAt: 1001, Message: "yes abcde"},
		{ID: "p-reply", UserID: acct, ChannelID: dm, CreateAt: 1002, RootID: promptPost, Message: "ok"},
		{ID: "p-hello", UserID: acct, ChannelID: dm, CreateAt: 1003, Message: "hello, a question"},
		{ID: "p-other", UserID: other, ChannelID: dm, CreateAt: 1004, Message: "yes abcde"},
		{ID: "p-before", UserID: acct, ChannelID: dm, CreateAt: 999, Message: "yes abcde"},
		{ID: "p-wrongid", UserID: acct, ChannelID: dm, CreateAt: 1005, Message: "yes fghij"},
	}
	r.bridge.posts = posts
	r.poll()
	carried := map[string]int{}
	for _, d := range r.pub.data {
		if m := decode(t, d); m["kind"] == "post" {
			carried[m["mm"].(string)]++
		}
	}
	for _, p := range posts[1:] {
		claimed := r.h.Claims(dm, p)
		if !claimed {
			carried[p.ID]++ // the person-DM reader carries what no prompt claims
		}
		if claimed != (p.ID == "p-top" || p.ID == "p-reply") {
			t.Fatalf("%s claimed %v", p.ID, claimed)
		}
		if r.h.Claims("dm-someone-else", p) {
			t.Fatalf("%s claimed in another DM", p.ID)
		}
	}
	for _, id := range []string{"p-top", "p-reply"} {
		if carried[id] != 1 {
			t.Fatalf("%s carried %d times", id, carried[id])
		}
	}
}

// RT-6.67 step 7: a prompt that closed still claims, for ClosedClaims, the answers
// written before its close: the reader that sees "yes abcde" after the close leaves
// it (no second carry, no no-prompt line). A post after the close, or one read
// after ClosedClaims, is the reader's.
func TestRT667AClosedPromptClaimsItsEarlierAnswers(t *testing.T) {
	r := opened(t)
	dm := "dm-" + acct
	before := mm.Post{ID: "p-yes", UserID: acct, ChannelID: dm, CreateAt: 1001, Message: "yes abcde"}
	r.bridge.posts = []mm.Post{before}
	r.poll()
	if _, err := r.do("coder", note10(rid, "done", true)); err != nil {
		t.Fatal(err)
	}
	if !r.h.Claims(dm, before) {
		t.Fatal("an answer written before the close is not claimed after it")
	}
	after := mm.Post{ID: "p-late", UserID: acct, ChannelID: dm, CreateAt: r.now.Add(time.Second).UnixMilli(),
		RootID: promptPost, Message: "ok"}
	if r.h.Claims(dm, after) {
		t.Fatal("a reply after the close is claimed")
	}
	r.now = r.now.Add(ClosedClaims + time.Second)
	if r.h.Claims(dm, before) {
		t.Fatal("claimed after ClosedClaims")
	}
}

// RT-6.67 step 7: the closed prompts are pruned at every close, not only by Claims.
func TestRT667ClosedPromptsArePrunedOnClose(t *testing.T) {
	r := newRig(t)
	r.h.mu.Lock()
	for i := range 100 {
		r.h.closedLocked(key{"coder", fmt.Sprint(i)}, &prompt{})
	}
	r.now = r.now.Add(ClosedClaims + time.Second)
	r.h.closedLocked(key{"coder", "last"}, &prompt{})
	n := len(r.h.closed)
	r.h.mu.Unlock()
	if n != 1 {
		t.Fatalf("%d closed prompts kept", n)
	}
}

// RT-6.67 step 7: "before the close" is Mattermost's time: with the bridge's clock
// an hour behind, an answer the poll read is still claimed after the close; one
// written after the poll's last read is not.
func TestRT667ClaimsComparesMattermostTimes(t *testing.T) {
	r := opened(t)
	dm := "dm-" + acct
	ahead := r.now.Add(time.Hour).UnixMilli()
	read := mm.Post{ID: "p-read", UserID: acct, ChannelID: dm, CreateAt: ahead, Message: "yes abcde"}
	r.bridge.posts = []mm.Post{read}
	r.poll()
	if _, err := r.do("coder", note10(rid, "done", true)); err != nil {
		t.Fatal(err)
	}
	if !r.h.Claims(dm, read) {
		t.Fatal("an answer read before the close is not claimed: the bridge's clock behind")
	}
	unread := mm.Post{ID: "p-unread", UserID: acct, ChannelID: dm, CreateAt: ahead + 1, RootID: promptPost, Message: "ok"}
	if r.h.Claims(dm, unread) {
		t.Fatal("a post the poll never read is claimed")
	}
}

// RT-6.67 step 7: a prompt that lapses (its 24 h) claims, as one closed, the
// answers its poll read.
func TestRT667ALapsedPromptStillClaims(t *testing.T) {
	r := opened(t)
	dm := "dm-" + acct
	answer := mm.Post{ID: "p-yes", UserID: acct, ChannelID: dm, CreateAt: 1001, Message: "yes abcde"}
	r.bridge.posts = []mm.Post{answer}
	r.poll()
	r.now = r.now.Add(Lifetime)
	r.poll() // expires it
	if !r.h.Claims(dm, answer) {
		t.Fatal("a lapsed prompt's answer is not claimed")
	}
}

// RT-6.67 step 11: OpenIDs names the agent's open prompts, and no other agent's:
// an agent's reply to a person's DM may not name one.
func TestRT667OpenIDsNameTheAgentsOpenPrompts(t *testing.T) {
	r := opened(t)
	if got := fmt.Sprint(r.h.OpenIDs("coder")); got != "[abcde]" {
		t.Fatalf("open %s", got)
	}
	if got := r.h.OpenIDs("someone-else"); len(got) != 0 {
		t.Fatalf("another agent's: %v", got)
	}
}

// RT-6.67 step 11: a prompt still being posted is open too: its id is named.
func TestRT667OpenIDsNameAPromptBeingPosted(t *testing.T) {
	r := opened(t)
	r.h.mu.Lock()
	for _, p := range r.h.open {
		p.pending = true
	}
	r.h.mu.Unlock()
	if got := fmt.Sprint(r.h.OpenIDs("coder")); got != "[abcde]" {
		t.Fatalf("open %s", got)
	}
}

// RT-6.67 step 7: an answer this handler carried is claimed after the close even
// when its poll's read position stayed behind (a later failure in that poll).
func TestRT667ACarriedAnswerIsClaimedAfterTheClose(t *testing.T) {
	r := opened(t)
	dm := "dm-" + acct
	late := mm.Post{ID: "p-late", UserID: acct, ChannelID: dm, CreateAt: 1 << 50, Message: "yes abcde"}
	r.h.mu.Lock()
	for _, p := range r.h.open {
		p.seenPosts[late.ID] = true
	}
	r.h.mu.Unlock()
	if _, err := r.do("coder", note10(rid, "done", true)); err != nil {
		t.Fatal(err)
	}
	if !r.h.Claims(dm, late) {
		t.Fatal("a carried answer is not claimed after the close")
	}
}

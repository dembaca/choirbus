package permission

import (
	"testing"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// RT-6.67 step 7: Claims is the poll's own predicate. What the open prompt takes as
// its answer the poll carries once, and Claims says so for the person-DM reader,
// which leaves exactly those posts; everything else in the DM is the reader's.
// Each post is carried by one path: an answer once by the poll, never by the reader.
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
	// closed, the prompt claims nothing: a late "ok" under it is the reader's, which
	// reads its root and answers the no-prompt line (persondm's tests)
	if _, err := r.do("coder", note10(rid, "done", true)); err != nil {
		t.Fatal(err)
	}
	if r.h.Claims(dm, mm.Post{ID: "late", UserID: acct, CreateAt: 1010, RootID: promptPost}) {
		t.Fatal("a closed prompt claims a reply")
	}
}

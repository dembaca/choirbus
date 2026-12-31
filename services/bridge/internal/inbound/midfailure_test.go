package inbound

// RT-6.42 step 4 and its error table: a publish refused after the seen check
// carries nothing and marks nothing, and the retry carries it exactly once -
// neither lost nor doubled. The mark is written after the publish returns, so a
// refusal leaves the post, the reaction or its removal to be carried again.

import (
	"context"
	"slices"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mmws"
	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// RT-6.42 step 4: a post whose publish is refused (a right not there yet) is
// not marked carried and its watermark does not move; the retry's catch-up
// reads it from the watermark on and carries it once.
func TestAPostWhosePublishIsRefusedIsCarriedOnceOnTheRetry(t *testing.T) {
	var pub *refuseNth
	r := newRigWith(t, nil, func(b *Bridge) { pub = newRefuseNth(b.NATS, 1); b.NATS = pub })
	t.Cleanup(pub.release) // a test that stops early must not leave the bridge in the publish
	r.connect(1)           // the first start sets the watermark
	r.none(t)
	before, ok, _ := r.kv.Watermark(context.Background(), "home")
	if !ok {
		t.Fatal("no watermark after the first start")
	}
	at := now()
	id := pid(1)
	r.mm.setPosts(map[string]any{"id": id, "user_id": aliceID, "channel_id": cid, "message": "go ahead",
		"create_at": at, "update_at": at})
	r.send(alicePost(id, at)) // the seen check passes, then the publish is refused
	held(t, pub)
	if done, _ := r.seen.Post(context.Background(), id); done {
		t.Fatal("a post whose publish is refused is marked carried")
	}
	if wm, _, _ := r.kv.Watermark(context.Background(), "home"); wm != before {
		t.Fatalf("watermark %d after the refusal, want it where it was at %d", wm, before)
	}
	if got := pub.attempts(); !slices.Equal(got, []string{id}) {
		t.Fatalf("tried %v, want the post once and refused", got)
	}
	pub.release()
	if _, body := r.next(t); body["mm"] != id || body["kind"] != "post" {
		t.Fatalf("the retry carried %v, want the post once", body)
	}
	if !marked(t, r.seen, id) {
		t.Fatal("the post the retry carried is not marked")
	}
	// exactly once: the next read finds it marked and carries nothing
	r.up.Store(0)
	r.connect(2)
	r.none(t)
	if got := pub.attempts(); !slices.Equal(got, []string{id, id}) {
		t.Fatalf("tried %v, want the post once refused and once taken", got)
	}
}

// RT-6.42 step 4: a reaction whose publish is refused is not counted as
// carried; the retry's catch-up finds it on the post and carries it once.
func TestAReactionWhosePublishIsRefusedIsCarriedOnceOnTheRetry(t *testing.T) {
	var pub *refuseNth
	r := newRigWith(t, nil, func(b *Bridge) { pub = newRefuseNth(b.NATS, 1); b.NATS = pub })
	t.Cleanup(pub.release) // a test that stops early must not leave the bridge in the publish
	r.connect(1)           // the first start sets the watermark
	r.none(t)
	at, post := now(), pid(4)
	key := "eyes " + aliceID
	// an agent's ask, older than the watermark: the read returns it for its
	// reaction, and carries no post of its own
	r.mm.setPosts(map[string]any{"id": post, "user_id": otherID, "channel_id": cid, "message": "may I?",
		"create_at": at - 60000, "update_at": at - 60000, "metadata": map[string]any{
			"reactions": []any{map[string]any{"user_id": aliceID, "post_id": post,
				"emoji_name": "eyes", "create_at": at}}}})
	r.send(&mmws.Reaction{PostID: post, UserID: aliceID, ChannelID: cid, EmojiName: "eyes",
		CreateAt: at, Added: true})
	held(t, pub)
	if kinds, _ := r.seen.Reactions(context.Background(), post); kinds[key] != "" {
		t.Fatalf("a reaction whose publish is refused is counted: %v", kinds)
	}
	pub.release()
	if _, body := r.next(t); body["kind"] != "reaction" || body["mm"] != post || body["emoji"] != "eyes" {
		t.Fatalf("the retry carried %v, want the reaction once", body)
	}
	if !counted(t, r.seen, post, key, "reaction") {
		t.Fatal("the reaction the retry carried is not counted")
	}
	// exactly once: the next read finds it counted and carries nothing
	r.up.Store(0)
	r.connect(2)
	r.none(t)
	if got := pub.attempts(); !slices.Equal(got, []string{post, post}) {
		t.Fatalf("tried %v, want the reaction once refused and once taken", got)
	}
}

// RT-6.42 step 4: a removal whose publish is refused is not counted either;
// the retry reads the post's reactions again and carries the removal once, not
// twice - a host would count a second one as a second person taking it back.
func TestARemovalWhosePublishIsRefusedIsCarriedOnceOnTheRetry(t *testing.T) {
	var pub *refuseNth
	r := newRigWith(t, nil, func(b *Bridge) { pub = newRefuseNth(b.NATS, 2); b.NATS = pub })
	t.Cleanup(pub.release) // a test that stops early must not leave the bridge in the publish
	r.connect(1)           // the first start sets the watermark
	r.none(t)
	at, post := now(), pid(4)
	key := "eyes " + aliceID
	ask := func(reactions ...any) map[string]any {
		return map[string]any{"id": post, "user_id": otherID, "channel_id": cid, "message": "may I?",
			"create_at": at - 60000, "update_at": at - 60000,
			"metadata": map[string]any{"reactions": reactions}}
	}
	r.mm.setPosts(ask(map[string]any{"user_id": aliceID, "post_id": post, "emoji_name": "eyes", "create_at": at}))
	r.send(&mmws.Reaction{PostID: post, UserID: aliceID, ChannelID: cid, EmojiName: "eyes",
		CreateAt: at, Added: true})
	if _, body := r.next(t); body["kind"] != "reaction" {
		t.Fatalf("carried %v, want the reaction", body)
	}
	if !counted(t, r.seen, post, key, "reaction") {
		t.Fatal("the reaction carried live is not counted")
	}
	// the person takes it back while the socket is away: the read finds the
	// removal, and its publish is refused
	r.mm.setPosts(ask())
	r.connect(2)
	held(t, pub)
	if kinds, _ := r.seen.Reactions(context.Background(), post); kinds[key] != "reaction" {
		t.Fatalf("a removal whose publish is refused is counted: %v", kinds)
	}
	pub.release()
	if _, body := r.next(t); body["kind"] != "unreaction" || body["mm"] != post || body["emoji"] != "eyes" {
		t.Fatalf("the retry carried %v, want the removal once", body)
	}
	if !counted(t, r.seen, post, key, "unreaction") {
		t.Fatal("the removal the retry carried is not counted")
	}
	// exactly once: the next read finds it counted and carries nothing
	r.up.Store(0)
	r.connect(3)
	r.none(t)
	if got := pub.attempts(); !slices.Equal(got, []string{post, post, post}) {
		t.Fatalf("tried %v, want the reaction once taken and the removal once taken", got)
	}
}

// counted waits until the seen bucket counts the post's key as want: the count
// is written after the publish returns, so it can trail the message out.
func counted(t *testing.T, seen *store.Seen, post, key, want string) bool {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for {
		if kinds, err := seen.Reactions(context.Background(), post); err == nil && kinds[key] == want {
			return true
		}
		if time.Now().After(deadline) {
			return false
		}
		time.Sleep(5 * time.Millisecond)
	}
}

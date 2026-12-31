package inbound

// RT-6.42 step 1 and its error table, the rows 42aq asked for (n1:ai-agent-bus-dev:75782): a catch-up whose
// steps fail leaves the watermark where it was, an unreadable watermark is an error and not a first start, a
// home whose channel cannot be read is unbound until it can, an unreadable account retries, and a read that
// comes back out of order still goes out oldest first.

import (
	"context"
	"errors"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mmws"
)

// RT-6.42 step 1: the read of the posts failing moves no watermark - the posts it did not return are not
// behind it.
func TestAReadOfThePostsThatFailsMovesNoWatermark(t *testing.T) {
	r := newRig(t, nil)
	r.connect(1) // the first start sets the watermark
	r.none(t)
	t0 := now()
	r.up.Store(0)
	time.Sleep(100 * time.Millisecond) // no signal tick moves the watermark now
	if err := r.kv.SetWatermark(context.Background(), "home", t0-2000); err != nil {
		t.Fatal(err)
	}
	r.mm.failPathAlways("/channels/" + cid + "/posts")
	r.connect(2)
	r.none(t)
	if wm, ok, _ := r.kv.Watermark(context.Background(), "home"); !ok || wm != t0-2000 {
		t.Fatalf("watermark %d %v after a read that failed, want it where it was at %d", wm, ok, t0-2000)
	}
}

// RT-6.42 step 1: a watermark that cannot be read is an error, never a first start - a first start would set
// one and carry nothing, which is the opposite of waiting for the store.
func TestAWatermarkThatCannotBeReadIsNoFirstStart(t *testing.T) {
	var st *brokenWatermark
	r := newRigWith(t, nil, func(b *Bridge) { st = &brokenWatermark{Store: b.Store}; b.Store = st })
	r.connect(1)
	r.none(t)
	if _, ok, _ := r.kv.Watermark(context.Background(), "home"); ok {
		t.Fatal("a watermark that could not be read was written anyway")
	}
	if got := st.sets.Load(); got != 0 {
		t.Fatalf("the store had %d watermark writes after an unreadable one, want none", got)
	}
}

// RT-6.42 step 1 and ADR-016 decision 4: a home whose channel cannot be read is bound to none, so nothing live
// is taken from that channel; once the check passes it is bound and caught up, and live posts are taken again.
// (An already-bound home cannot lose its id to a failing read in a test: the id is kept for two minutes,
// homes.openTTL, and the set has no clock a test can move. The retry is the home's first successful start, so it
// writes the watermark and carries nothing from before it - that is the other row's business.)
func TestAHomeWhoseChannelCannotBeReadTakesNothingLive(t *testing.T) {
	r := newRig(t, nil)
	channel := "/teams/name/team/channels/name/home"
	r.mm.failPathAlways(channel)
	r.connect(1) // the first bind fails: the home is bound to no channel and stopped
	r.none(t)
	r.send(alicePost(pid(1), now())) // a live post of the channel it is not bound to
	r.none(t)
	// the check passes again: the retry binds the home, and the first start writes its watermark
	r.mm.clearFailPath(channel)
	deadline := time.Now().Add(3 * time.Second)
	for {
		if _, ok, _ := r.kv.Watermark(context.Background(), "home"); ok {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the home was never bound again: no watermark written")
		}
		time.Sleep(5 * time.Millisecond)
	}
	// bound again is live again
	r.send(alicePost(pid(2), now()))
	if _, body := r.next(t); body["mm"] != pid(2) {
		t.Fatalf("carried %v live after the bind, want the second post", body["mm"])
	}
}

// RT-6.42 step 4: an account that cannot be read is the bridge's to retry - the reaction is neither dropped
// nor counted, and the retry's catch-up carries it once.
func TestAReactionWhoseAccountCannotBeReadIsRetried(t *testing.T) {
	r := newRig(t, nil)
	r.connect(1)
	r.none(t)
	at, post := now(), pid(4)
	key := "eyes " + aliceID
	r.mm.setPosts(map[string]any{"id": post, "user_id": otherID, "channel_id": cid, "message": "may I?",
		"create_at": at - 60000, "update_at": at - 60000, "metadata": map[string]any{
			"reactions": []any{map[string]any{"user_id": aliceID, "post_id": post,
				"emoji_name": "eyes", "create_at": at}}}})
	r.mm.mu.Lock()
	r.mm.failUser[aliceID] = 1 // her account read fails once
	r.mm.mu.Unlock()
	r.send(&mmws.Reaction{PostID: post, UserID: aliceID, ChannelID: cid, EmojiName: "eyes",
		CreateAt: at, Added: true})
	if _, body := r.next(t); body["kind"] != "reaction" || body["mm"] != post {
		t.Fatalf("carried %v, want the reaction the retry found", body)
	}
	if !counted(t, r.seen, post, key, "reaction") {
		t.Fatal("the reaction the retry carried is not counted")
	}
}

// RT-6.42 step 2 and step 4: a failed read of the number a post or a reaction refers to stops the carry - the
// event does not go out without it.
func TestAFailedSeqReadStopsInsteadOfGoingOutWithoutIt(t *testing.T) {
	var st *brokenSeq
	r := newRigWith(t, nil, func(b *Bridge) { st = &brokenSeq{Store: b.Store}; b.Store = st })
	r.connect(1)
	r.none(t)
	post, at := pid(4), now()
	r.send(&mmws.Reaction{PostID: post, UserID: aliceID, ChannelID: cid, EmojiName: "eyes",
		CreateAt: at, Added: true})
	r.none(t)
	if st.reads.Load() == 0 {
		t.Fatal("the number was never read: the reaction went out before it")
	}
	if kinds, _ := r.seen.Reactions(context.Background(), post); kinds["eyes "+aliceID] != "" {
		t.Fatalf("a reaction whose number could not be read is counted: %v", kinds)
	}
}

// RT-6.42 step 1: the read's answer is not taken in the order it comes back. Two posts of the same create_at
// go out by id, the smaller first, whatever order the server's `order` names - the client sorts by create_at
// alone and keeps ties in the server's order (mm/postList.posts), so this is the sort's own row.
func TestTheReadsPostsGoOutByIDWhenTheirTimesAreEqual(t *testing.T) {
	r := newRig(t, nil)
	r.connect(1) // the first start
	r.none(t)
	t0 := now()
	r.up.Store(0)
	time.Sleep(100 * time.Millisecond) // no signal tick moves the watermark now
	if err := r.kv.SetWatermark(context.Background(), "home", t0-2000); err != nil {
		t.Fatal(err)
	}
	at := t0 - 1000
	first, second := pid(1), pid(2) // "q..." sorts before "r..."
	// the larger id first, as Mattermost's `order` may answer it
	r.mm.setPosts(
		map[string]any{"id": second, "user_id": aliceID, "channel_id": cid, "message": "second",
			"create_at": at, "update_at": at},
		map[string]any{"id": first, "user_id": aliceID, "channel_id": cid, "message": "first",
			"create_at": at, "update_at": at},
	)
	r.connect(2)
	if _, got := r.next(t); got["mm"] != first {
		t.Fatalf("carried %v first, want the smaller id %v at the same create_at", got["mm"], first)
	}
	if _, got := r.next(t); got["mm"] != second {
		t.Fatalf("carried %v second, want %v", got["mm"], second)
	}
	r.none(t)
}

// brokenWatermark is the bridge's store with a watermark that cannot be read: an error, not a first start.
type brokenWatermark struct {
	Store
	sets atomic.Int64
}

func (s *brokenWatermark) Watermark(context.Context, string) (int64, bool, error) {
	return 0, false, errors.New("BUS_BRIDGE: the bucket could not be read")
}

func (s *brokenWatermark) SetWatermark(ctx context.Context, home string, ms int64) error {
	s.sets.Add(1)
	return s.Store.SetWatermark(ctx, home, ms)
}

// brokenSeq is the bridge's store with a number that cannot be read.
type brokenSeq struct {
	Store
	reads atomic.Int64
}

func (s *brokenSeq) Seq(ctx context.Context, home, post string) (uint64, bool, error) {
	s.reads.Add(1)
	return 0, false, errors.New("BUS_BRIDGE: the sequence could not be read")
}

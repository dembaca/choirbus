package inbound

// The catch-up's order and its watermark (RT-6.42 step 1 and its error table):
// what it reads first, where it stops when a step does not hold, and when the
// watermark moves - at the end of a whole read, never past a post that was not
// carried.

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/bridge/internal/store"
)

// RT-6.42 step 1: a home without a watermark gets one, at Mattermost's clock,
// and nothing from before it is carried - the read of its posts is not made at
// all, so a post older than the first start never goes out.
func TestTheFirstStartSetsTheWatermarkBeforeAnyRead(t *testing.T) {
	at := now()
	r := newRig(t, nil)
	r.mm.setPosts(map[string]any{"id": pid(1), "user_id": aliceID, "channel_id": cid, "message": "before",
		"create_at": at - 1000, "update_at": at - 1000})
	r.connect(1)
	r.none(t)
	wm, ok, err := r.kv.Watermark(context.Background(), "home")
	if !ok || err != nil || wm < at-1000 || wm > now()+1000 {
		t.Fatalf("the first start's watermark %d %v %v, want Mattermost's clock near %d", wm, ok, err, at)
	}
	if paths := r.mm.asked(); hasPath(paths, "/channels/"+cid+"/posts") {
		t.Fatalf("the first start read the posts: %v", paths)
	}
}

// RT-6.42 step 1 and its error table: the catch-up stops at the first step that
// does not hold, and reads no further. The rights and the records are decided
// before any REST read; then the bridge's own account, the home's channel and
// the server's time, in that order, and the home's posts only once all three
// answered.
func TestTheCatchUpStopsInOrder(t *testing.T) {
	channel := "/teams/name/team/channels/name/home"
	for _, tc := range []struct {
		step string
		set  func(*Bridge)
		fail string
		want []string // the REST paths asked, in order, until the stop
	}{
		{"the rights", func(b *Bridge) { b.Held = func(string) bool { return false } }, "", nil},
		{"the records", func(b *Bridge) { b.Anchors = notRead{} }, "", nil},
		{"the bridge's own account", nil, "/users/me", []string{"/users/me"}},
		{"the home's channel", nil, channel, []string{"/users/me", channel}},
		{"the server's time", nil, "/system/ping", []string{"/users/me", channel, "/system/ping"}},
	} {
		t.Run(tc.step, func(t *testing.T) {
			r := newRigWith(t, nil, tc.set)
			if tc.fail != "" {
				r.mm.failPathAlways(tc.fail)
			}
			r.connect(1)
			r.none(t) // the events channel is unbuffered: the first read is done
			asked := r.mm.asked()
			if len(asked) < len(tc.want) || !slices.Equal(asked[:len(tc.want)], tc.want) {
				t.Fatalf("read %v, want %v and no further step", asked, tc.want)
			}
			if hasPath(asked, "/channels/"+cid+"/posts") {
				t.Fatalf("the posts were read after %s stopped the catch-up: %v", tc.step, asked)
			}
			if _, ok, err := r.kv.Watermark(context.Background(), "home"); ok || err != nil {
				t.Fatalf("a catch-up that stopped at %s set a watermark (%v %v)", tc.step, ok, err)
			}
		})
	}
}

// RT-6.42 step 1: a read that fails half way moves no watermark, so it never
// moves past a post that was not carried; the posts carried before the failure
// stay marked, and the retry carries the rest exactly once - the watermark
// moves only at the end of a whole read.
func TestACatchUpsWatermarkMovesOnlyWhenTheWholeReadWentThrough(t *testing.T) {
	var pub *refuseNth
	r := newRigWith(t, nil, func(b *Bridge) { pub = newRefuseNth(b.NATS, 2); b.NATS = pub })
	t.Cleanup(pub.release) // a test that stops early must not leave the bridge in the publish
	r.connect(1)           // the first start sets the watermark
	r.none(t)
	t0 := now()
	r.up.Store(0)
	time.Sleep(100 * time.Millisecond) // no signal tick moves the watermark now
	if err := r.kv.SetWatermark(context.Background(), "home", t0-2000); err != nil {
		t.Fatal(err)
	}
	older, newer := pid(1), pid(2)
	r.mm.setPosts(
		map[string]any{"id": older, "user_id": aliceID, "channel_id": cid, "message": "older",
			"create_at": t0 - 1900, "update_at": t0 - 1900},
		map[string]any{"id": newer, "user_id": aliceID, "channel_id": cid, "message": "newer",
			"create_at": t0 - 1800, "update_at": t0 - 1800},
	)
	r.connect(2)
	if _, body := r.next(t); body["mm"] != older {
		t.Fatalf("carried %v, want the older post first", body["mm"])
	}
	held(t, pub) // the read's second publish is refused, and held there
	if got := pub.attempts(); !slices.Equal(got, []string{older, newer}) {
		t.Fatalf("tried %v, want both posts, the newer refused", got)
	}
	// the read stopped at the newer post: the watermark has not moved past it
	if wm, ok, _ := r.kv.Watermark(context.Background(), "home"); !ok || wm != t0-2000 {
		t.Fatalf("watermark %d %v after a read that failed half way, want it where it was at %d", wm, ok, t0-2000)
	}
	if done, _ := r.seen.Post(context.Background(), older); !done {
		t.Fatal("the post carried before the failure is not marked")
	}
	if done, _ := r.seen.Post(context.Background(), newer); done {
		t.Fatal("the post whose publish was refused is marked carried")
	}
	pub.release()
	if _, body := r.next(t); body["mm"] != newer {
		t.Fatalf("the retry carried %v, want the newer post", body["mm"])
	}
	if !marked(t, r.seen, newer) {
		t.Fatal("the post the retry carried is not marked")
	}
	// nothing carried twice: the next read finds both marked
	r.up.Store(0)
	r.connect(3)
	r.none(t) // the events channel is unbuffered: the read that moved it is done
	// the watermark moved once the whole read went through, on Mattermost's
	// clock (a whole second at worst behind), never before the post it carried
	if wm, _, _ := r.kv.Watermark(context.Background(), "home"); wm < t0-1800 {
		t.Fatalf("watermark %d after the whole read, want it past the newer post at %d", wm, t0-1800)
	}
	if got := pub.attempts(); !slices.Equal(got, []string{older, newer, newer}) {
		t.Fatalf("tried %v, want the older once and the newer twice - refused, then taken", got)
	}
}

// notRead is the account records before their consumer read them (Anchors).
type notRead struct{}

func (notRead) Anchor(string) string                { return "" }
func (notRead) Bound(string, string, string) string { return "" }
func (notRead) CaughtUp() bool                      { return false }

// refuseNth refuses the nth publish of the people's subjects (bus.hu.) and
// holds it until the test lets it go, so what the failed step left behind can be
// read before the retry; a signal goes through. attempts are the Mattermost
// post ids of every publish tried, in order.
type refuseNth struct {
	inner Publisher
	nth   int
	mu    sync.Mutex
	tries []string
	held  chan struct{} // closed once the refused publish is held
	letGo chan struct{} // closed by the test to let the refusal through
	once  sync.Once
}

func newRefuseNth(inner Publisher, nth int) *refuseNth {
	return &refuseNth{inner: inner, nth: nth, held: make(chan struct{}), letGo: make(chan struct{})}
}

// release lets the held refusal through, once: a test that stops before it must
// not leave the bridge's goroutine in the publish.
func (p *refuseNth) release() { p.once.Do(func() { close(p.letGo) }) }

// held waits until the refused publish is held, or fails: nothing was carried.

func (p *refuseNth) Publish(subject string, data []byte) error {
	return p.PublishMsg(&nats.Msg{Subject: subject, Data: data})
}

func (p *refuseNth) PublishMsg(m *nats.Msg) error {
	if !strings.HasPrefix(m.Subject, "bus.hu.") {
		return p.inner.PublishMsg(m)
	}
	var body struct {
		MM string `json:"mm"`
	}
	_ = json.Unmarshal(m.Data, &body)
	p.mu.Lock()
	p.tries = append(p.tries, body.MM)
	refuse := len(p.tries) == p.nth
	p.mu.Unlock()
	if refuse {
		close(p.held)
		<-p.letGo
		return fmt.Errorf("publish %s: refused: permissions violation", m.Subject)
	}
	return p.inner.PublishMsg(m)
}

// held waits until the refused publish is held, or fails the test: nothing was
// carried, and a test that waited here would hang instead of naming that.
func held(t *testing.T, p *refuseNth) {
	t.Helper()
	select {
	case <-p.held:
	case <-time.After(3 * time.Second):
		t.Fatal("the publish was not refused: nothing was carried")
	}
}

// attempts are the posts whose publish was tried, in order.
func (p *refuseNth) attempts() []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]string(nil), p.tries...)
}

// hasPath says the REST path was asked.
func hasPath(paths []string, want string) bool { return slices.Contains(paths, want) }

// marked waits until the seen bucket says the post was carried: the mark is
// written after the publish returns, so it can trail the message out.
func marked(t *testing.T, seen *store.Seen, post string) bool {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for {
		if done, err := seen.Post(context.Background(), post); err == nil && done {
			return true
		}
		if time.Now().After(deadline) {
			return false
		}
		time.Sleep(5 * time.Millisecond)
	}
}

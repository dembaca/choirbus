package inbound

import (
	"context"
	"encoding/json"
	"math"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mmws"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

// nextMsg is the next people's message on NATS as it came, headers and all.
func (r *rig) nextMsg(t *testing.T) (*nats.Msg, map[string]any) {
	t.Helper()
	select {
	case m := <-r.out:
		var body map[string]any
		if err := json.Unmarshal(m.Data, &body); err != nil {
			t.Fatalf("%s: %v", m.Data, err)
		}
		return m, body
	case <-time.After(3 * time.Second):
		t.Fatal("nothing carried onto NATS")
	}
	return nil, nil
}

// RT-6.42 step 1, RT-6.11, RT-6.13 step 7: a yes counts only from a post that was
// never edited, also in the catch-up. The catch-up reads posts created after its
// bound with their text as it is now; one edited before the read is carried with
// that text and the header Cb-Edited (its edit_at), never as an ordinary post, so
// a host shows it edited and a yes in it approves nothing. A post never edited
// carries no such header.
func TestRT642AYesCountsOnlyFromAPostNeverEditedAlsoInTheCatchUp(t *testing.T) {
	r := newRig(t, nil)
	r.connect(1) // first start: the watermark
	r.none(t)
	wm, _, _ := r.kv.Watermark(context.Background(), "home")
	r.up.Store(0) // the socket drops
	ask := pid(3) // an agent's ask, older than the watermark
	r.mm.setPosts(
		map[string]any{"id": ask, "user_id": otherID, "channel_id": cid, "message": "may I?",
			"create_at": wm - 120000, "update_at": wm - 120000, "metadata": map[string]any{}},
		map[string]any{"id": pid(5), "user_id": aliceID, "channel_id": cid, "root_id": ask,
			"message": "yes, go ahead", "create_at": wm + 400, "update_at": wm + 450, "edit_at": wm + 450,
			"metadata": map[string]any{}},
		map[string]any{"id": pid(6), "user_id": aliceID, "channel_id": cid, "message": "during the gap",
			"create_at": wm + 500, "update_at": wm + 500, "metadata": map[string]any{}},
	)
	r.connect(2)
	var edited bool
	for {
		m, body := r.nextMsg(t)
		switch body["mm"] {
		case pid(5):
			if got := m.Header.Get(HeaderEdited); got != strconv.FormatInt(wm+450, 10) {
				t.Fatalf("an edited reply went out from the catch-up without %s (got %q): %v",
					HeaderEdited, got, body)
			}
			if body["text"] != "yes, go ahead" {
				t.Fatalf("the edited post's text as it is now: %v", body)
			}
			edited = true
		case pid(6):
			if len(m.Header) != 0 {
				t.Fatalf("a post never edited carries headers: %v", m.Header)
			}
			if !edited {
				t.Fatal("the edited reply was not carried")
			}
			return // the post never edited after it: the read is through
		}
	}
}

// RT-6.42 step 1: a live post carries no header, and a live frame of an edit is
// still not carried.
func TestALivePostCarriesNoEditedHeader(t *testing.T) {
	r := newRig(t, nil)
	r.connect(1)
	r.send(&mmws.Posted{PostID: pid(5), UserID: aliceID, ChannelID: cid, Message: "edited",
		CreateAt: 1, EditAt: 2})
	r.none(t)
	r.send(&mmws.Posted{PostID: pid(6), UserID: aliceID, ChannelID: cid, Message: "new", CreateAt: 3})
	m, body := r.nextMsg(t)
	if body["mm"] != pid(6) || len(m.Header) != 0 {
		t.Fatalf("a live post: %v %v", m.Header, body)
	}
}

// RT-6.42 step 2: the BUS stream's 64 KiB count a message's headers and body
// together; the body is cut to MaxBody, so the largest body with the largest
// headers the bridge sets still fits, where a body of the whole 64 KiB would not.
func TestTheBodyLeavesRoomForTheHeaders(t *testing.T) {
	l := newLab(t)
	ctx := context.Background()
	if _, err := l.js.CreateStream(ctx, jetstream.StreamConfig{Name: "SIZE", Subjects: []string{"size.>"},
		MaxMsgSize: 64 << 10, Storage: jetstream.MemoryStorage}); err != nil {
		t.Fatal(err)
	}
	raw, err := EncodePost(PostBody{Text: strings.Repeat("\u0001", MaxText), Name: strings.Repeat("a", 64),
		MM: pid(1), MMRoot: pid(2), Root: math.MaxUint64, Files: 0})
	if err != nil || len(raw) > MaxBody || len(raw) < MaxBody-6 {
		t.Fatalf("%d bytes: %v", len(raw), err)
	}
	most := Header(map[string]int64{HeaderWritten: math.MaxInt64, HeaderEdited: math.MaxInt64,
		HeaderPromptWritten: math.MaxInt64})
	if _, err := l.js.PublishMsg(ctx, &nats.Msg{Subject: "size.a", Data: raw, Header: most}); err != nil {
		t.Fatalf("the largest body with the largest headers: %v", err)
	}
	whole := make([]byte, 64<<10)
	copy(whole, raw)
	if _, err := l.js.PublishMsg(ctx, &nats.Msg{Subject: "size.b", Data: whole, Header: most}); err == nil {
		t.Fatal("the stream took 64 KiB of body beside headers: the headers do not count")
	}
}

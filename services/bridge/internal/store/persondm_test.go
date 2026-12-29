package store

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/nats-io/nats.go/jetstream"
)

// RT-6.67 steps 1, 2 and 12: the person-DM reader's keys: the watermark and the
// notice in the bridge's bucket (only `pdm.` keys of one to three tokens), the
// carried post in the seen bucket.
func TestRT667PersonDMKeys(t *testing.T) {
	kv, nc := open(t)
	ctx := context.Background()
	if _, ok, err := kv.PDM(ctx, "pdm.w.agent-a"); ok || err != nil {
		t.Fatalf("a key before any write: %v %v", ok, err)
	}
	if err := kv.SetPDM(ctx, "pdm.n.agent-a.abc", []byte(`{"reason":"nohost"}`)); err != nil {
		t.Fatal(err)
	}
	v, ok, err := kv.PDM(ctx, "pdm.n.agent-a.abc")
	if !ok || err != nil || string(v) != `{"reason":"nohost"}` {
		t.Fatalf("%q %v %v", v, ok, err)
	}
	if err := kv.DeletePDM(ctx, "pdm.n.agent-a.abc"); err != nil {
		t.Fatal(err)
	}
	if _, ok, _ := kv.PDM(ctx, "pdm.n.agent-a.abc"); ok {
		t.Fatal("deleted, still there")
	}
	if err := kv.DeletePDM(ctx, "pdm.n.agent-a.never"); err != nil {
		t.Fatalf("a missing key: %v", err)
	}
	for _, bad := range []string{"wm.home", "pdm.", "pdm.a.b.c.d", "pdm.w.a*", "pdm.w.a>b"} {
		if err := kv.SetPDM(ctx, bad, []byte("1")); err == nil {
			t.Fatalf("%q was written", bad)
		}
	}
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	if err := CreateSeenBucket(ctx, js); err != nil {
		t.Fatal(err)
	}
	seen, err := OpenSeen(ctx, nc, "BUS_BRIDGE_SEEN")
	if err != nil {
		t.Fatal(err)
	}
	const post = "post0000000000000000000001"
	if _, ok, err := seen.DMPost(ctx, post); ok || err != nil {
		t.Fatalf("%v %v", ok, err)
	}
	if err := seen.MarkDMPost(ctx, post, "c agent-a dm1"); err != nil {
		t.Fatal(err)
	}
	if v, ok, err := seen.DMPost(ctx, post); !ok || err != nil || v != "c agent-a dm1" {
		t.Fatalf("%q %v %v", v, ok, err)
	}
	if ok, _ := seen.Post(ctx, post); ok {
		t.Fatal("a DM's key reads as a home post's")
	}
}

// RT-6.13 step 7, RT-6.67 step 7: the line on a yes from an edited post is kept
// per post and edit in the seen bucket (`e.<post>.<edit_at>`), so a restarted
// bridge reads it; another edit of the post is a key of its own.
func TestRT667EditedYesLineKeys(t *testing.T) {
	_, nc := open(t)
	ctx := context.Background()
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	if err := CreateSeenBucket(ctx, js); err != nil {
		t.Fatal(err)
	}
	seen, err := OpenSeen(ctx, nc, "BUS_BRIDGE_SEEN")
	if err != nil {
		t.Fatal(err)
	}
	const post = "post0000000000000000000001"
	if ok, err := seen.EditedTold(ctx, post, 1500); ok || err != nil {
		t.Fatalf("before any write: %v %v", ok, err)
	}
	if err := seen.MarkEditedTold(ctx, post, 1500); err != nil {
		t.Fatal(err)
	}
	reopened, err := OpenSeen(ctx, nc, "BUS_BRIDGE_SEEN")
	if err != nil {
		t.Fatal(err)
	}
	if ok, err := reopened.EditedTold(ctx, post, 1500); !ok || err != nil {
		t.Fatalf("after the write, reopened: %v %v", ok, err)
	}
	if ok, _ := reopened.EditedTold(ctx, post, 1600); ok {
		t.Fatal("another edit reads as told")
	}
	if _, ok, _ := reopened.DMPost(ctx, post); ok {
		t.Fatal("the line's key reads as a judged DM")
	}
	if ok, _ := reopened.Post(ctx, post); ok {
		t.Fatal("the line's key reads as a carried post")
	}
	for _, bad := range []struct {
		post string
		at   int64
	}{{"a.b", 1500}, {"a*", 1500}, {"", 1500}, {post, 0}, {post, -1}} {
		if err := seen.MarkEditedTold(ctx, bad.post, bad.at); err == nil {
			t.Fatalf("%q at %d was written", bad.post, bad.at)
		}
	}
}

// RT-6.67 step 10: a carried DM with files keeps its mark `pdm.c.<post>` in the
// bridge's bucket; the sweep deletes the marks older than its bound, through the
// index, and keeps the younger ones.
func TestRT667DMFileMarksAndTheirSweep(t *testing.T) {
	kv, _ := open(t)
	ctx := context.Background()
	t0 := time.Unix(1_700_000_000, 0)
	old, young := "post0000000000000000000001", "post0000000000000000000002"
	if err := kv.MarkDMFile(ctx, old, DMFileMark{Agent: "agent-a", Channel: "dm1", At: t0}); err != nil {
		t.Fatal(err)
	}
	if err := kv.MarkDMFile(ctx, young, DMFileMark{Agent: "agent-a", Channel: "dm1", At: t0.Add(10 * 24 * time.Hour)}); err != nil {
		t.Fatal(err)
	}
	m, ok, err := kv.DMFile(ctx, old)
	if !ok || err != nil || m.Agent != "agent-a" || m.Channel != "dm1" || !m.At.Equal(t0) {
		t.Fatalf("%+v %v %v", m, ok, err)
	}
	n, err := kv.SweepDMFiles(ctx, t0.Add(DMFileKeep+time.Hour).Add(-DMFileKeep))
	if n != 1 || err != nil {
		t.Fatalf("swept %d: %v", n, err)
	}
	if _, ok, _ := kv.DMFile(ctx, old); ok {
		t.Fatal("the old mark was kept")
	}
	if _, ok, _ := kv.DMFile(ctx, young); !ok {
		t.Fatal("the young mark was swept")
	}
	if n, _ := kv.SweepDMFiles(ctx, t0.Add(DMFileKeep+time.Hour).Add(-DMFileKeep)); n != 0 {
		t.Fatalf("swept again: %d", n)
	}
}

// RT-6.67 step 10: a full index refuses a new mark and drops none before its time.
func TestRT667AFullDMFileIndexRefuses(t *testing.T) {
	kv, _ := open(t)
	ctx := context.Background()
	old := maxDMFileMarks
	maxDMFileMarks = 2
	t.Cleanup(func() { maxDMFileMarks = old })
	t0 := time.Unix(1_700_000_000, 0)
	for i, p := range []string{"post0000000000000000000001", "post0000000000000000000002"} {
		if err := kv.MarkDMFile(ctx, p, DMFileMark{Agent: "a", Channel: "dm", At: t0.Add(time.Duration(i) * time.Second)}); err != nil {
			t.Fatal(err)
		}
	}
	if err := kv.MarkDMFile(ctx, "post0000000000000000000003", DMFileMark{Agent: "a", Channel: "dm", At: t0}); !errors.Is(err, ErrDMFilesFull) {
		t.Fatalf("a third mark: %v", err)
	}
	for _, p := range []string{"post0000000000000000000001", "post0000000000000000000002"} {
		if _, ok, _ := kv.DMFile(ctx, p); !ok {
			t.Fatalf("%s was dropped", p)
		}
	}
	if _, ok, _ := kv.DMFile(ctx, "post0000000000000000000003"); ok {
		t.Fatal("the refused mark was written")
	}
}

package store

import (
	"context"
	"testing"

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

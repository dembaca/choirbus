package notices

import (
	"strings"
	"testing"

	"github.com/nats-io/nats.go/jetstream"

	"log/slog"
)

// RT-6.45 (#1253): a bucket made with a count the server refuses (this test's
// server is a single one) is made with 1 and a warning; an unset count makes
// no warning.
func TestABucketRefusedAtThreeIsMadeWithOne(t *testing.T) {
	_, js := jsServer(t)
	logs := &syncBuffer{}
	if _, err := OpenReplicas(ctx5(t), js, slog.New(slog.NewTextHandler(logs, nil)), 3); err != nil {
		t.Fatal(err)
	}
	st, err := js.Stream(ctx5(t), "KV_"+Bucket)
	if err != nil {
		t.Fatal(err)
	}
	if n := st.CachedInfo().Config.Replicas; n != 1 {
		t.Fatalf("replicas %d", n)
	}
	if !strings.Contains(logs.String(), "replicas refused at creation") || !strings.Contains(logs.String(), "KV_"+Bucket) {
		t.Fatalf("log: %s", logs.String())
	}
	_, js2 := jsServer(t)
	logs2 := &syncBuffer{}
	if _, err := OpenReplicas(ctx5(t), js2, slog.New(slog.NewTextHandler(logs2, nil)), 0); err != nil || strings.Contains(logs2.String(), "refused") {
		t.Fatalf("unset: %v %s", err, logs2.String())
	}
	var _ jetstream.JetStream = js
}

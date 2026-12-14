package store

import (
	"context"
	"strings"
	"testing"
	"time"

	natsserver "github.com/nats-io/nats-server/v2/server"
	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

// 0.120.0: the login service makes the buckets, so a bucket may exist before the bridge starts
// with a configuration the files do not have. Each setting that lets its values travel past the
// bridge's rights, or be changed from outside, refuses the open, for both buckets.
func TestABucketMadeBeforeTheBridgeWithAnUnsafeShapeIsRefused(t *testing.T) {
	srv, err := natsserver.NewServer(&natsserver.Options{Host: "127.0.0.1", Port: -1, JetStream: true,
		StoreDir: t.TempDir(), NoLog: true, NoSigs: true})
	if err != nil {
		t.Fatal(err)
	}
	go srv.Start()
	if !srv.ReadyForConnections(5 * time.Second) {
		t.Fatal("nats-server not ready")
	}
	t.Cleanup(srv.Shutdown)
	nc, err := nats.Connect(srv.ClientURL())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(nc.Close)
	js, err := jetstream.New(nc)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	if _, err := js.CreateStream(ctx, jetstream.StreamConfig{Name: "OTHER", Subjects: []string{"other.>"}}); err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		name, want string
		change     func(*jetstream.StreamConfig)
	}{
		{"sources", "sources", func(c *jetstream.StreamConfig) {
			c.Sources = []*jetstream.StreamSource{{Name: "OTHER"}}
		}},
		{"mirror", "mirror", func(c *jetstream.StreamConfig) {
			c.Subjects = nil
			c.Mirror = &jetstream.StreamSource{Name: "OTHER"}
		}},
		{"republish", "republishes", func(c *jetstream.StreamConfig) {
			c.RePublish = &jetstream.RePublish{Source: ">", Destination: "bus.copy.>"}
		}},
		{"subject transform", "transforms", func(c *jetstream.StreamConfig) {
			c.SubjectTransform = &jetstream.SubjectTransformConfig{Source: ">", Destination: "t.>"}
		}},
		{"another subject", "subjects", func(c *jetstream.StreamConfig) {
			c.Subjects = append(c.Subjects, "bus.hu.home.x")
		}},
		{"deletes allowed", "deny_delete", func(c *jetstream.StreamConfig) { c.DenyDelete = false }},
	}
	for _, b := range []struct {
		bucket string
		config func() (jetstream.StreamConfig, error)
		open   func(context.Context, *nats.Conn, string) error
	}{
		{"BUS_BRIDGE", OperatorConfig, func(ctx context.Context, nc *nats.Conn, n string) error { _, err := Open(ctx, nc, n); return err }},
		{"BUS_BRIDGE_SEEN", SeenConfig, func(ctx context.Context, nc *nats.Conn, n string) error { _, err := OpenSeen(ctx, nc, n); return err }},
	} {
		for _, c := range cases {
			cfg, err := b.config()
			if err != nil {
				t.Fatal(err)
			}
			c.change(&cfg)
			if cfg.Mirror != nil {
				cfg.AllowRollup, cfg.DenyDelete = false, false // a mirror takes none of these
			}
			if _, err := js.CreateStream(ctx, cfg); err != nil {
				t.Fatalf("%s, %s: the test's stream was not made: %v", b.bucket, c.name, err)
			}
			err = b.open(ctx, nc, b.bucket)
			if err == nil || !strings.Contains(err.Error(), c.want) {
				t.Errorf("%s with %s: opened, or refused for another reason: %v", b.bucket, c.name, err)
			}
			if err := js.DeleteStream(ctx, "KV_"+b.bucket); err != nil {
				t.Fatal(err)
			}
		}
	}
}

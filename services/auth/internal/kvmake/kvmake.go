// Package kvmake makes a key-value bucket with the configured replica count
// (CB_AUTH_JS_REPLICAS, RT-6.45): the directory's and the notices' bucket.
package kvmake

import (
	"context"
	"errors"
	"log/slog"

	"github.com/nats-io/nats.go/jetstream"
)

// Create makes the bucket of cfg with replicas replicas (0 and 1: one). A
// server that refuses the count with an answer (a single server, fewer nodes
// than replicas) gets the bucket with 1 and a warning: a later start, with the
// nodes there, raises it (consumers.EnsureReplicas). A missing answer is no
// refusal. log may be nil.
func Create(ctx context.Context, js jetstream.JetStream, cfg jetstream.KeyValueConfig, replicas int, log *slog.Logger) (jetstream.KeyValue, error) {
	if replicas < 2 {
		return js.CreateKeyValue(ctx, cfg)
	}
	cfg.Replicas = replicas
	kv, err := js.CreateKeyValue(ctx, cfg)
	var api *jetstream.APIError
	if err == nil || !errors.As(err, &api) || errors.Is(err, jetstream.ErrBucketExists) {
		return kv, err
	}
	if log == nil {
		log = slog.Default()
	}
	log.Warn("consumers: replicas refused at creation, made with 1; a later start raises it", "stream", "KV_"+cfg.Bucket,
		"want", replicas, "reason", err.Error())
	cfg.Replicas = 1
	return js.CreateKeyValue(ctx, cfg)
}

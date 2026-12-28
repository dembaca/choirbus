// Package kvmake makes a key-value bucket with the configured replica count
// (CB_AUTH_JS_REPLICAS, RT-6.45): the directory's and the notices' bucket.
package kvmake

import (
	"context"
	"errors"
	"fmt"
	"log/slog"

	"github.com/nats-io/nats.go/jetstream"

	"github.com/dembaca/choirbus/services/auth/internal/jsready"
)

// Create makes the bucket of cfg with replicas replicas (0 and 1: one). A
// server that refuses the count with an answer (a single server, fewer nodes
// than replicas) gets the bucket with 1 and a warning: a later start, with the
// nodes there, raises it (consumers.EnsureReplicas). A missing answer is no
// refusal, and neither is "JetStream system temporarily unavailable" (10008),
// which a cluster that is still starting answers to everything: Create waits
// for it (jsready, two minutes) and tries again. log may be nil.
func Create(ctx context.Context, js jetstream.JetStream, cfg jetstream.KeyValueConfig, replicas int, log *slog.Logger) (jetstream.KeyValue, error) {
	var kv jetstream.KeyValue
	step := func(c context.Context) (err error) {
		kv, err = createOnce(c, js, cfg, replicas, log)
		return err
	}
	if replicas < 2 {
		err := jsready.Wait(ctx, log, "KV_"+cfg.Bucket, step, jsready.NotReady)
		return kv, err
	}
	// A configured cluster: no answer and a peer still offline wait too; the budget spent on
	// a peer that is offline, the bucket is made with 1 and the warning says what to do.
	err := jsready.WaitCluster(ctx, log, "KV_"+cfg.Bucket, step, jsready.ClusterNotReady)
	if !jsready.PeersDown(err) {
		return kv, err
	}
	if cerr := ctx.Err(); cerr != nil {
		// the caller's time ended in a pause: no spent budget, no fallback; both errors return,
		// so the cause shows in the log
		return kv, fmt.Errorf("%w; the last JetStream answer: %w", cerr, err)
	}
	if log == nil {
		log = slog.Default()
	}
	cfg.Replicas = 1
	kv, ferr := js.CreateKeyValue(ctx, cfg)
	if ferr != nil {
		return kv, fmt.Errorf("%w (the first try with %d copies: %v)", ferr, replicas, err)
	}
	// the warning says the bucket was created with 1 copy: only after it was
	log.Warn(OneCopyWarning("KV_"+cfg.Bucket), "stream", "KV_"+cfg.Bucket, "want", replicas, "reason", err.Error())
	return kv, nil
}

// OneCopyWarning is the warning for a stream made with 1 copy because not all nodes were up.
func OneCopyWarning(stream string) string {
	return "stream " + stream + " was created with 1 copy because not all nodes were up; set CB_AUTH_JS_REPLICAS again " +
		"and restart the login service once all nodes are up, the replica update step raises it; it needs the right " +
		"$JS.API.STREAM.UPDATE." + stream + " (see section 8.3: commented out in the example config)"
}

func createOnce(ctx context.Context, js jetstream.JetStream, cfg jetstream.KeyValueConfig, replicas int, log *slog.Logger) (jetstream.KeyValue, error) {
	if replicas < 2 {
		return js.CreateKeyValue(ctx, cfg)
	}
	cfg.Replicas = replicas
	kv, err := js.CreateKeyValue(ctx, cfg)
	var api *jetstream.APIError
	if err == nil || !errors.As(err, &api) || errors.Is(err, jetstream.ErrBucketExists) || jsready.ClusterNotReady(err) {
		return kv, err
	}
	if log == nil {
		log = slog.Default()
	}
	cfg.Replicas = 1
	kv, ferr := js.CreateKeyValue(ctx, cfg)
	if ferr != nil {
		return kv, fmt.Errorf("%w (the first try with %d copies: %v)", ferr, replicas, err)
	}
	log.Warn("consumers: replicas refused at creation, made with 1; a later start raises it", "stream", "KV_"+cfg.Bucket,
		"want", replicas, "reason", err.Error())
	return kv, nil
}

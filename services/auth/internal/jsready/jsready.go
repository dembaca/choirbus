// Package jsready makes the login service wait for a JetStream that is still
// starting (RT-6.45, #1253): the first start in a cluster whose nodes are not
// all up answers every API request, a stream's creation or info included, with
// 503 / err_code 10008 "JetStream system temporarily unavailable" until the
// meta leader is elected, and a request that is tried again a moment later
// goes through.
package jsready

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/nats-io/nats.go/jetstream"
)

// errNotReady is the API's err_code for "JetStream system temporarily
// unavailable" (nats-server errors.json: JSClusterNotAvailErr).
const errNotReady = 10008

// The wait: a step that is not ready is tried again, the pause doubling from
// First up to Max, for Budget in all (variables, so tests can shorten them).
var (
	Budget = 2 * time.Minute
	First  = time.Second
	Max    = 10 * time.Second
)

// NotReady says err is the API's "temporarily unavailable" answer (10008).
func NotReady(err error) bool {
	var api *jetstream.APIError
	return errors.As(err, &api) && int(api.ErrorCode) == errNotReady
}

// Wait runs step and, while it fails with an error notReady accepts, runs it
// again after a pause, with one line per failed attempt that names what
// (the stream) and the cause. Any other error, and the end of ctx, return at
// once; after Budget the last error returns, wrapped in the clear sentence.
// log may be nil.
func Wait(ctx context.Context, log *slog.Logger, what string, step func(context.Context) error, notReady func(error) bool) error {
	if log == nil {
		log = slog.Default()
	}
	start := time.Now()
	pause := First
	for {
		err := step(ctx)
		if err == nil || !notReady(err) || ctx.Err() != nil {
			return err
		}
		if time.Since(start)+pause > Budget {
			return fmt.Errorf("JetStream still not ready after %s: %w", Budget, err)
		}
		log.Warn(fmt.Sprintf("JetStream is not ready yet: %v; trying again", err), "stream", what, "in", pause.String())
		select {
		case <-ctx.Done():
			return err
		case <-time.After(pause):
		}
		pause = min(pause*2, Max)
	}
}

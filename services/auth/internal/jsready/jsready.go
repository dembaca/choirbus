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

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

// The API's err_codes for "JetStream system temporarily unavailable"
// (nats-server errors.json: JSClusterNotAvailErr) and for "no suitable peers for
// placement, peer offline" (JSClusterNoPeersErrF, HTTP 400: a leader exists, a
// peer is still offline).
const (
	errNotReady  = 10008
	errPeersDown = 10005
)

// The wait: a step that is not ready is tried again, the pause doubling from
// First up to Max, for Budget in all (variables, so tests can shorten them).
var (
	Budget = 2 * time.Minute
	First  = time.Second
	Max    = 10 * time.Second
	// Attempt is the wait for one request's answer in WaitCluster.
	Attempt = 5 * time.Second
)

type budgetKey struct{}

// WithBudget returns a context that carries one deadline, Budget from now, for every Wait and
// WaitCluster that runs under it: the whole start shares one budget instead of each request
// having its own (#1253: with one node down BUS would use two minutes and PRESENCE the rest of
// the start's time). Created once at the start, when the replica count is above 1.
func WithBudget(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithCancel(context.WithValue(ctx, budgetKey{}, time.Now().Add(Budget)))
}

// deadline is the end of the shared budget, or Budget from now for a wait that has none of its own.
func deadline(ctx context.Context) time.Time {
	if d, ok := ctx.Value(budgetKey{}).(time.Time); ok {
		return d
	}
	return time.Now().Add(Budget)
}

// NotReady says err is the API's "temporarily unavailable" answer (10008).
func NotReady(err error) bool {
	var api *jetstream.APIError
	return errors.As(err, &api) && int(api.ErrorCode) == errNotReady
}

// PeersDown says err is the API's "no suitable peers for placement" (10005).
func PeersDown(err error) bool {
	var api *jetstream.APIError
	return errors.As(err, &api) && int(api.ErrorCode) == errPeersDown
}

// NoAnswer says err is a request that got no answer: its time ran out or no
// server listens on the subject.
func NoAnswer(err error) bool {
	return errors.Is(err, context.DeadlineExceeded) || errors.Is(err, nats.ErrTimeout) || errors.Is(err, nats.ErrNoResponders)
}

// ClusterNotReady is what a configured cluster (replicas above 1) that is still
// starting answers: 10008, 10005 (a peer is offline) or nothing at all.
func ClusterNotReady(err error) bool { return NotReady(err) || PeersDown(err) || NoAnswer(err) }

// Wait runs step and, while it fails with an error notReady accepts, runs it
// again after a pause, with one line per failed attempt that names what
// (the stream) and the cause. Any other error, and the end of ctx, return at
// once; after Budget (or the end of the budget WithBudget gave the whole start) the last error returns,
// wrapped in the clear sentence.
// log may be nil.
func Wait(ctx context.Context, log *slog.Logger, what string, step func(context.Context) error, notReady func(error) bool) error {
	return wait(ctx, log, what, step, notReady, 0)
}

// WaitCluster is Wait for a configured cluster (replicas above 1): an embedded
// cluster does not answer a request at all before a meta leader exists, so each
// try has its own timeout, Attempt, and one that gets no answer is "not ready
// yet" like 10008. The end of ctx still stops it.
func WaitCluster(ctx context.Context, log *slog.Logger, what string, step func(context.Context) error, notReady func(error) bool) error {
	return wait(ctx, log, what, step, notReady, Attempt)
}

func wait(ctx context.Context, log *slog.Logger, what string, step func(context.Context) error, notReady func(error) bool, attempt time.Duration) error {
	if log == nil {
		log = slog.Default()
	}
	end := deadline(ctx)
	began := time.Now()
	pause := First
	for {
		err := try(ctx, step, attempt)
		if err == nil || !notReady(err) || ctx.Err() != nil {
			return err
		}
		if time.Now().Add(pause).After(end) {
			return fmt.Errorf("JetStream still not ready after %s: %w", time.Since(began).Round(time.Millisecond), err)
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

// try is one step; with attempt set it has its own timeout, and an error that
// is that timeout says so.
func try(ctx context.Context, step func(context.Context) error, attempt time.Duration) error {
	if attempt <= 0 {
		return step(ctx)
	}
	c, cancel := context.WithTimeout(ctx, attempt)
	defer cancel()
	err := step(c)
	if err != nil && ctx.Err() == nil && c.Err() != nil && NoAnswer(err) {
		return fmt.Errorf("no answer within %s (a cluster without a meta leader does not answer): %w", attempt, err)
	}
	return err
}

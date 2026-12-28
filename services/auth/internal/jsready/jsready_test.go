package jsready

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"strings"
	"testing"
	"time"

	"github.com/nats-io/nats.go/jetstream"
)

// RT-6.45 (#1253): a first start in a cluster that is still starting waits.

func fast(t *testing.T, budget time.Duration) {
	t.Helper()
	b, f, m := Budget, First, Max
	Budget, First, Max = budget, time.Millisecond, 4*time.Millisecond
	t.Cleanup(func() { Budget, First, Max = b, f, m })
}

var errBusy = errors.New("busy")

func busy(err error) bool { return errors.Is(err, errBusy) }

func TestWaitsUntilTheStepSucceedsAndLogsEachAttempt(t *testing.T) {
	fast(t, time.Minute)
	var buf bytes.Buffer
	log := slog.New(slog.NewTextHandler(&buf, nil))
	n := 0
	err := Wait(context.Background(), log, "BUS", func(context.Context) error {
		if n++; n < 4 {
			return errBusy
		}
		return nil
	}, busy)
	if err != nil || n != 4 {
		t.Fatalf("err %v after %d tries", err, n)
	}
	if got := strings.Count(buf.String(), "JetStream is not ready yet"); got != 3 {
		t.Fatalf("%d lines, want one per failed attempt (3):\n%s", got, buf.String())
	}
	if !strings.Contains(buf.String(), "BUS") || !strings.Contains(buf.String(), "busy") {
		t.Fatalf("a line names the stream and the cause:\n%s", buf.String())
	}
}

func TestOtherErrorsAreNotWaitedFor(t *testing.T) {
	fast(t, time.Minute)
	n := 0
	other := errors.New("insufficient resources")
	err := Wait(context.Background(), nil, "BUS", func(context.Context) error { n++; return other }, busy)
	if !errors.Is(err, other) || n != 1 {
		t.Fatalf("err %v after %d tries", err, n)
	}
}

func TestGivesUpAfterTheBudgetWithTheClearError(t *testing.T) {
	fast(t, 30*time.Millisecond)
	n := 0
	err := Wait(context.Background(), nil, "BUS", func(context.Context) error { n++; return errBusy }, busy)
	if !errors.Is(err, errBusy) || n < 2 || !strings.Contains(err.Error(), "still not ready") {
		t.Fatalf("err %v after %d tries", err, n)
	}
}

func TestAContextEndStopsTheWait(t *testing.T) {
	fast(t, time.Minute)
	ctx, cancel := context.WithCancel(context.Background())
	n := 0
	err := Wait(ctx, nil, "BUS", func(context.Context) error {
		if n++; n == 2 {
			cancel()
		}
		return errBusy
	}, busy)
	if !errors.Is(err, errBusy) || n != 2 {
		t.Fatalf("err %v after %d tries", err, n)
	}
}

func TestNotReadyIsErrCode10008Only(t *testing.T) {
	if !NotReady(&jetstream.APIError{Code: 503, ErrorCode: 10008}) {
		t.Error("10008 is not ready")
	}
	for _, c := range []jetstream.ErrorCode{10074, 10058, 10059} {
		if NotReady(&jetstream.APIError{Code: 500, ErrorCode: c}) {
			t.Errorf("%d is not 'not ready'", c)
		}
	}
	if NotReady(errors.New("x")) || NotReady(nil) {
		t.Error("a plain error is not")
	}
}

// Finding 1 (#1253): an embedded cluster without a meta leader does not
// answer at all; each try of WaitCluster has its own short timeout.
func TestWaitClusterGivesEachTryItsOwnTimeout(t *testing.T) {
	fast(t, time.Minute)
	old := Attempt
	Attempt = 30 * time.Millisecond
	t.Cleanup(func() { Attempt = old })
	var buf bytes.Buffer
	log := slog.New(slog.NewTextHandler(&buf, nil))
	n := 0
	start := time.Now()
	err := WaitCluster(context.Background(), log, "BUS", func(c context.Context) error {
		if n++; n < 3 {
			<-c.Done() // no answer
			return c.Err()
		}
		return nil
	}, func(err error) bool { return errors.Is(err, context.DeadlineExceeded) })
	if err != nil || n != 3 || time.Since(start) > 5*time.Second {
		t.Fatalf("err %v after %d tries in %s", err, n, time.Since(start))
	}
	if strings.Count(buf.String(), "no answer within") != 2 || !strings.Contains(buf.String(), "BUS") {
		t.Fatalf("one line per attempt naming the cause:\n%s", buf.String())
	}
}

func TestWaitClusterStopsWithItsContext(t *testing.T) {
	fast(t, time.Minute)
	Attempt = time.Hour
	t.Cleanup(func() { Attempt = 5 * time.Second })
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	err := WaitCluster(ctx, nil, "BUS", func(c context.Context) error { <-c.Done(); return c.Err() },
		func(err error) bool { return errors.Is(err, context.DeadlineExceeded) })
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("%v", err)
	}
}

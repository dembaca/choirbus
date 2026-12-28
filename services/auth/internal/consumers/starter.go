package consumers

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"sync/atomic"
	"time"

	"github.com/nats-io/nats.go"

	"github.com/dembaca/choirbus/services/auth/internal/notices"
)

// streamStarter is the start of a stream the logins go on without (GOALS,
// RT-6.46; ASKCARDS, #667; TRUST, ADR-024; PROMPTS, RT-6.43), like the theft
// notices' store (RT-6.35 step 6): off until the stream is there, tried again
// in the background while JetStream gives no answer (the sign of a missing
// right) or has no room for it (noRoom, #1017), the stream taken once a reload
// grants the rights or the room, without a restart. Once made, a stream that is
// gone again (a NATS restart drops the memory stream PROMPTS) is made again by the
// next consumer that finds it missing (Manager.remade, #1180).
type streamStarter struct {
	what   string       // the lines' subject: "the goal records"
	stream string       // the stream's name
	need   string       // the consumers' rights, named in the line that it is off
	bytes  int64        // the stream's max_bytes, named in the line that it has no room
	memory bool         // the stream is kept in memory, not on file
	off    *atomic.Bool // the Manager's switch: true while the stream is not there
	ensure func(context.Context) error

	log                 *slog.Logger
	try, wait, logEvery time.Duration
}

// start is GoalsStarter.Start and AskCardsStarter.Start: log, try, wait and
// logEvery as theirs, the Manager's log and the cadence of the theft notices'
// store unless set.
func (s streamStarter) start(ctx context.Context, m *Manager, log *slog.Logger, try, wait, logEvery time.Duration) (<-chan struct{}, error) {
	s.log, s.try, s.wait, s.logEvery = log, try, wait, logEvery
	if s.log == nil {
		s.log = m.log
	}
	if s.try <= 0 {
		s.try = notices.TryWithin
	}
	if s.wait <= 0 {
		s.wait = notices.RetryMax
	}
	if s.logEvery <= 0 {
		s.logEvery = notices.OffLogEvery
	}
	done := make(chan struct{})
	s.off.Store(true)
	m.remakes.Store(s.stream, s.ensure) // a stream gone later is made again by the next consumer (#1180)
	err := s.once(ctx)
	if err == nil {
		close(done)
		return done, nil
	}
	if errors.Is(err, ErrUnsafeStream) || ctx.Err() != nil || !noAnswer(err) && !noRoom(err) {
		return nil, err
	}
	s.offLine(err)
	go s.retry(ctx, done)
	return done, nil
}

// noAnswer says JetStream did not answer: a request without the right is
// dropped by the server, so it only times out.
func noAnswer(err error) bool {
	return errors.Is(err, context.DeadlineExceeded) || errors.Is(err, nats.ErrTimeout) || errors.Is(err, nats.ErrNoResponders)
}

// rightsMissing says err is the sign of a JetStream user without its rights: no answer at all.
// JetStream's answer comes first, as in streamErr: an error that carries one (a peer that is
// offline, with the caller's deadline beside it) is not blamed on the rights.
func rightsMissing(err error) bool {
	var answered *apiError
	return noAnswer(err) && !errors.As(err, &answered)
}

// The JetStream API's answers that the server or the account has no room for a
// stream (nats-server's errors.json, v2.15.3): an operator mends them (a
// larger store, a higher account limit) and the next try makes the stream.
const (
	errAccountResources = 10002 // JSAccountResourcesExceededErr: resource limits exceeded for account
	errNoResources      = 10023 // JSInsufficientResourcesErr: insufficient resources
	errMaxStreams       = 10027 // JSMaximumStreamsLimitErr: maximum number of streams reached
	errNoMemory         = 10028 // JSMemoryResourcesExceededErr: insufficient memory resources available
	errNoStorage        = 10047 // JSStorageResourcesExceededErr: insufficient storage resources available
	errNoLimits         = 10120 // JSNoLimitsErr: no JetStream default or applicable tiered limit present
	errStreamMaxBytes   = 10122 // JSStreamMaxStreamBytesExceeded: stream max bytes exceeds account limit max stream bytes
)

// noRoom says JetStream answered that it has no room for the stream (#1017):
// its store, or the account's JetStream limits, are too small for it.
func noRoom(err error) bool {
	var e *apiError
	if !errors.As(err, &e) {
		return false
	}
	switch e.ErrCode {
	case errAccountResources, errNoResources, errMaxStreams, errNoMemory, errNoStorage, errNoLimits, errStreamMaxBytes:
		return true
	}
	return false
}

// roomHint is what an operator gives the server so the stream fits.
func (s streamStarter) roomHint(err error) string {
	var e *apiError
	errors.As(err, &e)
	switch e.ErrCode {
	case errMaxStreams:
		return "the account's JetStream allows no more streams: raise its max_streams"
	case errStreamMaxBytes:
		return fmt.Sprintf("the account's JetStream limits do not allow it: a stream of %s needs max_bytes of at least that", mib(s.bytes))
	case errNoLimits:
		return "the account has no JetStream limits for it: give the account JetStream (max_mem and max_file)"
	}
	store, server, account := "on file", "max_file_store", "max_file"
	if s.memory {
		store, server, account = "in memory", "max_memory_store", "max_mem"
	}
	return fmt.Sprintf("the NATS server has no room for it: it keeps up to %s %s, so give JetStream that much free in %s (and in the account's %s where it sets one)",
		mib(s.bytes), store, server, account)
}

// mib is a size in MiB, as the setup guide names the streams' sizes.
func mib(b int64) string {
	return fmt.Sprintf("%d MiB", b>>20)
}

// orDefault is v, or d when v is not set (<= 0): a stream's max_bytes.
func orDefault(v, d int64) int64 {
	if v <= 0 {
		return d
	}
	return v
}

func (s streamStarter) once(ctx context.Context) error {
	c, cancel := context.WithTimeout(ctx, s.try)
	defer cancel()
	if err := s.ensure(c); err != nil {
		return err
	}
	s.off.Store(false)
	return nil
}

func (s streamStarter) retry(ctx context.Context, done chan struct{}) {
	defer close(done)
	logged := time.Now()
	told := false // the last line logged was of an unsafe stream
	wait := min(time.Second, s.wait)
	for {
		t := time.NewTimer(wait)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C:
		}
		err := s.once(ctx)
		if err == nil {
			s.log.Info(s.what+" are on", "stream", s.stream)
			return
		}
		if ctx.Err() != nil {
			return
		}
		s.log.Debug(s.what+": tried again", "reason", err.Error())
		unsafe := errors.Is(err, ErrUnsafeStream)
		if now := time.Now(); now.Sub(logged) >= s.logEvery || unsafe && !told {
			logged, told = now, unsafe
			s.offLine(err)
		}
		wait = min(2*wait, s.wait)
	}
}

// offLine is the one line that the stream's records are off. An unsafe stream
// found after the start has its own line, an error, since only an operator
// mends it: no retry does (the stream is looked at again all the same, so a
// mended one is taken).
func (s streamStarter) offLine(err error) {
	if errors.Is(err, ErrUnsafeStream) {
		s.log.Error(s.what + " are off: " + err.Error() +
			"; an operator must mend or remove the " + s.stream + " stream")
		return
	}
	need := s.need
	if noRoom(err) {
		need = s.roomHint(err)
	}
	s.log.Warn(s.what + " are off: " + err.Error() + "; " + need + "; trying again")
}

// softLog throttles the lines of a soft step's failures (goalsSoft,
// askCardsSoft): at most one every notices.OffLogEvery, with the number
// unlogged since.
type softLog struct {
	mu     sync.Mutex
	logged time.Time
	quiet  int64
}

// soft runs step within half the time left, so the login's other consumers
// keep theirs. Only a consumer of the name that is another's (errOtherAgent,
// errNotTheirs) is returned; any other failure is logged through l with event
// and who, and nil returned.
func (m *Manager) soft(ctx context.Context, l *softLog, event, who string, step func(context.Context) error) error {
	if dl, ok := ctx.Deadline(); ok {
		var cancel context.CancelFunc
		ctx, cancel = context.WithDeadline(ctx, time.Now().Add(time.Until(dl)/2))
		defer cancel()
	}
	err := step(ctx)
	if err == nil || errors.Is(err, errOtherAgent) || errors.Is(err, errNotTheirs) {
		return err
	}
	l.mu.Lock()
	now := m.cfg.Now()
	if !l.logged.IsZero() && now.Sub(l.logged) < notices.OffLogEvery {
		l.quiet++
		l.mu.Unlock()
		return nil
	}
	quiet := l.quiet
	l.logged, l.quiet = now, 0
	l.mu.Unlock()
	m.log.Warn("consumers", "event", event, "who", who, "unlogged", quiet, "err", fmt.Sprint(err))
	return nil
}

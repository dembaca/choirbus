package consumers

import (
	"context"
	"fmt"
	"slices"
	"sync"
	"time"
)

// A pause is lifted explicitly at its end (RT-6.35 step 3a). nats-server wakes a paused consumer
// once, when its timer (the monotonic clock) runs out, and the delivery loop it wakes then reads
// the wall clock: where that is still a hair before pause_until the loop goes back to sleep until
// the next message its filter takes. A changed pause wakes the loop too, and without a
// pause_until it reads no clock. So LiftPauses takes every pause off once it is over.
//
// What this service remembers (Manager.pauses) only says when to look. Whether a pause is over
// the server says, in the consumer's own state and by the one clock its delivery loop reads
// (liftOver): a pause that still runs, a newer one of a consumer made anew among them, is never
// lifted but looked at again at its end. The look and the lift hold the agent's lock, so no login
// of this instance makes the consumer anew between them. JetStream's pause request takes no
// condition, so a second instance of the service, which the deployment rules out (Section 7.1),
// could do so: a pause it sets in the one round trip between the two would be lifted early.

const (
	// liftEvery is how often LiftPauses looks for a pause that is over: in memory only.
	liftEvery = 250 * time.Millisecond
	// liftTimeout bounds one try with its wait for the agent's lock, and so how long a login of
	// that agent may wait for it.
	liftTimeout = 500 * time.Millisecond
	// liftTries is after how many failed tries in a row the log says so, once. A lift goes on
	// being tried, the listing at the start not.
	liftTries = 5
	// liftRetryMax bounds the wait before the next try, a second more for each failed one.
	liftRetryMax = 30 * time.Second
	// liftsAtOnce is how many consumers are looked at side by side.
	liftsAtOnce = 16
	// listTimeout bounds one listing of a stream's consumers at the start.
	listTimeout = 10 * time.Second
)

// pause is a consumer's pause as this service remembers it.
type pause struct {
	agent string
	look  time.Time // when to look at it (next), by Config.Now
	tries int       // failed ones in a row
}

// pauseState is what lifting reads of a consumer; the client's legacy ConsumerInfo has no pause.
type pauseState struct {
	Name   string `json:"name"`
	Config struct {
		Metadata   map[string]string `json:"metadata"`
		PauseUntil *time.Time        `json:"pause_until"`
	} `json:"config"`
	Paused    bool          `json:"paused"` // by the server's clock
	Remaining time.Duration `json:"pause_remaining"`
}

// LiftPauses lifts each pause of an agent's consumer at its end until ctx ends, and returns once
// nothing of it runs any more. At its start it looks once at the consumers that are there: the
// pauses an earlier process set and did not live to lift.
func (m *Manager) LiftPauses(ctx context.Context) {
	var wg sync.WaitGroup
	defer wg.Wait()
	always := func() bool { return true }
	for st, on := range map[string]func() bool{BusStream: always, PresenceStream: always,
		GoalsStream: m.GoalsOn, TrustStream: m.TrustOn, KeysStream: m.KeysOn} {
		wg.Go(func() { m.findPauses(ctx, st, on) })
	}
	t := time.NewTicker(liftEvery)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			m.liftDue(ctx)
		}
	}
}

// findPauses remembers every pause of the stream's agents' consumers, over or not. A listing that
// fails is tried again, liftTries times in all, then logged. While the stream is off (its starter's
// own line says why) nothing is asked: the look comes once it is on.
func (m *Manager) findPauses(ctx context.Context, stream string, on func() bool) {
	for tries := 1; ; {
		if on() {
			err := m.listPauses(ctx, stream)
			if err == nil || ctx.Err() != nil {
				return
			}
			if on() && tries >= liftTries {
				m.log.Warn("consumers", "event", "an earlier process's pauses not looked for", "stream", stream, "reason", err.Error())
				return
			}
			tries++
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(liftRetry(tries)):
		}
	}
}

func (m *Manager) listPauses(ctx context.Context, stream string) error {
	ctx, cancel := context.WithTimeout(ctx, listTimeout)
	defer cancel()
	for offset := 0; ; {
		var r struct {
			Total     int          `json:"total"`
			Consumers []pauseState `json:"consumers"`
		}
		err := m.api(ctx, "$JS.API.CONSUMER.LIST."+stream, map[string]int{"offset": offset}, &r)
		if isAPI(err, errStreamNotFound) { // a stream not made (yet) holds no consumer
			return nil
		}
		if err != nil {
			return fmt.Errorf("consumers of %s: %w", stream, err)
		}
		for _, ci := range r.Consumers {
			if agent := ci.Config.Metadata[metaAgent]; agent != "" && ci.Config.PauseUntil != nil {
				m.notePause(named{stream, ci.Name}, agent, m.cfg.Now().Add(ci.Remaining))
			}
		}
		if offset += len(r.Consumers); len(r.Consumers) == 0 || offset >= r.Total {
			return nil
		}
	}
}

// notePause has the consumer's pause looked at when end has come. It never waits.
func (m *Manager) notePause(c named, agent string, end time.Time) {
	m.pmu.Lock()
	defer m.pmu.Unlock()
	m.pauses[c] = pause{agent: agent, look: end}
}

// liftDue looks at every remembered pause whose time has come, and returns when all are done.
func (m *Manager) liftDue(ctx context.Context) {
	now := m.cfg.Now()
	due := map[named]pause{}
	m.pmu.Lock()
	for c, p := range m.pauses {
		if !p.look.After(now) {
			due[c] = p
		}
	}
	m.pmu.Unlock()
	var jobs []func() error
	for c, p := range due {
		jobs = append(jobs, func() error { m.lift(ctx, c, p); return nil })
	}
	for some := range slices.Chunk(jobs, liftsAtOnce) {
		_ = parallel(some) // each keeps its own failure (settle)
	}
}

// lift looks at one consumer under its agent's lock and lifts its pause when that is over.
func (m *Manager) lift(ctx context.Context, c named, p pause) {
	tctx, cancel := context.WithTimeout(ctx, liftTimeout)
	defer cancel()
	unlock, err := m.lockCtx(tctx, p.agent)
	if err != nil {
		m.settle(ctx, c, p, 0, fmt.Errorf("the agent's logins are busy: %w", err))
		return
	}
	defer unlock()
	left, err := m.liftOver(tctx, c, p.agent)
	m.settle(ctx, c, p, left, err)
}

// liftOver lifts the consumer's pause when the server says it is over; left is what remains of
// one that still runs. A consumer that is gone, another's or not paused needs nothing.
func (m *Manager) liftOver(ctx context.Context, c named, agent string) (left time.Duration, err error) {
	var ci pauseState
	err = m.api(ctx, "$JS.API.CONSUMER.INFO."+c.stream+"."+c.name, nil, &ci)
	switch {
	case err != nil:
		return 0, unlessGone(err)
	case ci.Config.PauseUntil == nil, ci.Config.Metadata[metaAgent] != agent:
		return 0, nil
	case ci.Paused:
		return max(ci.Remaining, time.Millisecond), nil
	}
	// No body: no pause_until any more, which JetStream calls a resume.
	return 0, unlessGone(m.api(ctx, "$JS.API.CONSUMER.PAUSE."+c.stream+"."+c.name, nil, nil))
}

// unlessGone is err, nil when it says that the consumer or its stream is not there.
func unlessGone(err error) error {
	if saysGone(err) || isAPI(err, errStreamNotFound) {
		return nil
	}
	return err
}

// settle forgets the pause p once nothing of it is left, else says when to look again. What was
// remembered anew meanwhile, a login's newer pause, stays.
func (m *Manager) settle(ctx context.Context, c named, p pause, left time.Duration, err error) {
	if ctx.Err() != nil {
		return // the service stops; the next one's start finds it
	}
	next := pause{agent: p.agent, look: m.cfg.Now().Add(left)}
	if err != nil {
		next.tries = p.tries + 1
		next.look = m.cfg.Now().Add(liftRetry(next.tries))
	}
	if next.tries == liftTries {
		m.log.Warn("consumers", "event", "pause not lifted, trying on", "agent", p.agent, "consumer", c.name, "reason", err.Error())
	}
	m.pmu.Lock()
	defer m.pmu.Unlock()
	if m.pauses[c] != p {
		return
	}
	if err == nil && left == 0 {
		delete(m.pauses, c)
		return
	}
	m.pauses[c] = next
}

// liftRetry is the wait after the nth failed try in a row.
func liftRetry(n int) time.Duration {
	return min(time.Duration(n)*time.Second, liftRetryMax)
}

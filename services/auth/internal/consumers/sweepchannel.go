package consumers

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/nats-io/nats.go"
)

// trimTimeout bounds the trimming of one console login's consumer, the wait for the
// person's lock included. One login holds the lock for less than this; when several queue,
// the consumer is read once more without the lock and deleted if it still names the home
// (trimOrDelete), and the sweep of a closed home (10 s) keeps time for that.
const trimTimeout = 2 * time.Second

// errConsumerDoesNotExist answers an update of a consumer that is gone.
const errConsumerDoesNotExist = 10149

// closing is a home that was halted or retired, with the filters that name it.
type closing struct {
	channel string
	named   map[string]bool
}

// names says whether a filter of the consumer names the home.
func (h closing) names(cfg nats.ConsumerConfig) bool {
	return slices.ContainsFunc(filtersOf(cfg), func(f string) bool { return h.named[f] })
}

// others are the consumer's filters that do not name the home.
func (h closing) others(cfg nats.ConsumerConfig) []string {
	return slices.DeleteFunc(filtersOf(cfg), func(f string) bool { return h.named[f] })
}

// trims says whether the consumer stays for its other homes: only a console login's does, never
// an agent's, whose extra filter is one an older release made.
func (h closing) trims(cfg nats.ConsumerConfig) bool {
	return cfg.Metadata[metaPerson] != "" && cfg.Metadata[metaAgent] == "" && len(h.others(cfg)) > 0
}

// without is the consumer's configuration without the home: its filters and the channels in
// its metadata, so that the login's next renewal without the home finds the consumer the same
// (samePerson) and keeps it.
func (h closing) without(cfg nats.ConsumerConfig) nats.ConsumerConfig {
	cfg.FilterSubject, cfg.FilterSubjects = "", h.others(cfg)
	if chs, ok := cfg.Metadata[metaChannels]; ok {
		left := slices.DeleteFunc(strings.Split(chs, ","), func(ch string) bool { return ch == h.channel })
		cfg.Metadata = maps.Clone(cfg.Metadata)
		cfg.Metadata[metaChannels] = strings.Join(left, ",")
	}
	return cfg
}

// loginConsumer names a console login's consumer and the person it is for.
type loginConsumer struct{ stream, name, person string }

// trimming takes the home out of consumers in the background, each on its own, so that one
// busy login holds up no other. A failure does not stop the others.
type trimming struct {
	m    *Manager
	home closing
	wg   sync.WaitGroup
	mu   sync.Mutex
	errs []error
}

func (t *trimming) start(ctx context.Context, cs []loginConsumer) {
	for _, c := range cs {
		t.wg.Go(func() {
			err := t.m.trimOrDelete(ctx, c, t.home)
			t.mu.Lock()
			defer t.mu.Unlock()
			t.errs = append(t.errs, err)
		})
	}
}

// wait returns once every trim that was started is done, with their errors joined.
func (t *trimming) wait() error {
	t.wg.Wait()
	return errors.Join(t.errs...)
}

// trimOrDelete takes the home out of one consumer, and deletes the consumer when that fails: a
// closed home's records must not go on, and the login's next credential makes it again (#1813).
// Where trim held the person's lock, it deleted the consumer under that lock, so what it read is
// what goes. Where it did not get the lock in its time (a login holds it), or the delete under the
// lock failed, the consumer is read once more without the lock, within rereadTimeout: one that is
// gone or names the home no more was made anew by a login and is left alone; one that still names
// the home is deleted, also one a login made anew with it, and so is one the read fails on (a closed
// home never stays readable). One round trip is left between that read and the delete in which a
// login could still make the consumer anew and lose it until its next credential (before #1813 it
// was the whole time since the sweep listed it); closing that too would need the lock, which would
// make the close wait for the logins.
func (m *Manager) trimOrDelete(ctx context.Context, c loginConsumer, home closing) error {
	seen, err := m.trim(ctx, c, home)
	if err == nil {
		return nil
	}
	return m.deleteUnlessRemade(ctx, c, home, seen, err)
}

// errLockBusy: trim did not get the person's lock in its time, a login holds it.
var errLockBusy = errors.New("lock not obtained, the person's logins are busy")

// trim takes the home out of a console login's consumer, which keeps its position. It holds
// the person's lock and reads the consumer again under it, since a login may have made it anew
// after the sweep listed it: one that is gone or names the home no more is left alone. Where
// that read, or the update, fails, or the consumer is no longer this person's with another home,
// it deletes the consumer under the same lock (deleteHeld). It holds the lock for half of
// trimTimeout for the trim and a quarter for that delete at most, and never past trimTimeout: a
// stream that does not answer leaves the trim of the same person's consumer on another stream its
// time. An error says the consumer may still name the home, wrapping errLockBusy when the lock was
// not obtained; the consumer read under the lock comes with it, when there was one.
func (m *Manager) trim(ctx context.Context, c loginConsumer, home closing) (*consumerInfo, error) {
	ctx, cancel := context.WithTimeout(ctx, trimTimeout)
	defer cancel()
	unlock, err := m.lockCtx(ctx, "person\x00"+c.person)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", errLockBusy, err)
	}
	defer unlock()
	seen, err := m.trimHeld(ctx, c, home)
	if err == nil {
		return nil, nil
	}
	return seen, m.deleteHeld(ctx, c, home, err)
}

// trimHeld is trim's work under the lock, within half of trimTimeout. It returns the consumer
// it read, when it read one.
func (m *Manager) trimHeld(ctx context.Context, c loginConsumer, home closing) (*consumerInfo, error) {
	ctx, cancel := context.WithTimeout(ctx, trimTimeout/2)
	defer cancel()
	ci, err := m.info(ctx, c.stream, c.name)
	if err != nil {
		return nil, err
	}
	if ci == nil || !home.names(ci.Config) {
		return nil, nil
	}
	if ci.Config.Metadata[metaPerson] != c.person || !home.trims(ci.Config) {
		return ci, errors.New("it is no longer this person's with another home")
	}
	if err := m.updateOnly(ctx, c, home.without(ci.Config)); err != nil {
		return ci, err
	}
	m.log.Info("consumers", "event", "home removed from the filters", "person", c.person, "consumer", c.name,
		"home", home.channel, "reason", closedReason)
	return nil, nil
}

// deleteHeld deletes the consumer trim could not trim, still under its lock, within a quarter of
// trimTimeout. Its error wraps why.
func (m *Manager) deleteHeld(ctx context.Context, c loginConsumer, home closing, why error) error {
	ctx, cancel := context.WithTimeout(ctx, trimTimeout/4)
	defer cancel()
	if err := m.delete(ctx, c.stream, c.name); err != nil {
		return fmt.Errorf("%w; the delete under the lock failed: %w", why, err)
	}
	m.logDeleted(c, home, why, true)
	return nil
}

// rereadTimeout bounds the read without the lock after a trim that did not delete: it adds to
// the close only where the stream does not answer, and there the delete waits too.
const rereadTimeout = trimTimeout / 4

// deleteUnlessRemade reads the consumer again without the lock and deletes it unless a login made
// it anew without the home (trimOrDelete). seen is the consumer trim read under the lock, if any:
// one made anew since that still names the home is deleted all the same, and the log says so.
func (m *Manager) deleteUnlessRemade(ctx context.Context, c loginConsumer, home closing, seen *consumerInfo, why error) error {
	rctx, cancel := context.WithTimeout(ctx, rereadTimeout)
	ci, err := m.info(rctx, c.stream, c.name)
	cancel()
	switch {
	case err != nil:
		why = fmt.Errorf("%w; the read again failed: %w", why, err)
	case ci == nil:
		m.logLeft(c, home, why, "gone")
		return nil
	case !home.names(ci.Config):
		m.logLeft(c, home, why, "names the home no more")
		return nil
	case seen != nil && !ci.Created.Equal(seen.Created):
		why = fmt.Errorf("%w; made anew since, still naming the home", why)
	}
	if err := m.delete(ctx, c.stream, c.name); err != nil {
		return fmt.Errorf("%w; then: %w", why, err)
	}
	m.logDeleted(c, home, why, false)
	return nil
}

// logDeleted logs a consumer deleted instead of trimmed, and why.
func (m *Manager) logDeleted(c loginConsumer, home closing, why error, underLock bool) {
	m.log.Warn("consumers", "event", "home not removed from the filters, consumer deleted", "person", c.person,
		"consumer", c.name, "home", home.channel, "under_lock", underLock, "reason", why.Error())
	m.log.Info("consumers", "event", "removed", "person", c.person, "consumer", c.name, "reason", closedReason, "by", "filter")
}

// logLeft logs a consumer left alone after the read without the lock: a login made it anew.
func (m *Manager) logLeft(c loginConsumer, home closing, why error, found string) {
	m.log.Info("consumers", "event", "home not removed from the filters, consumer left as a login made it anew",
		"person", c.person, "consumer", c.name, "home", home.channel, "found", found, "reason", why.Error())
}

// updateOnly updates a consumer in place, with its position. The client's UpdateConsumer names
// no action, so it would make a consumer that is gone; this one leaves it gone, without an error.
func (m *Manager) updateOnly(ctx context.Context, c loginConsumer, cfg nats.ConsumerConfig) error {
	req := struct {
		Stream string              `json:"stream_name"`
		Config nats.ConsumerConfig `json:"config"`
		Action string              `json:"action"`
	}{c.stream, cfg, "update"}
	err := m.api(ctx, "$JS.API.CONSUMER.CREATE."+c.stream+"."+c.name, req, nil)
	if err != nil && !saysGone(err) {
		return fmt.Errorf("update consumer %s: %w", c.name, err)
	}
	return nil
}

// saysGone: JetStream answered that there is no such consumer.
func saysGone(err error) bool {
	return isAPI(err, errConsumerDoesNotExist) || isAPI(err, errConsumerNotFound)
}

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
// the consumer is deleted instead, and the sweep of a closed home (10 s) keeps time for that.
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

// trimOrDelete takes the home out of one consumer and deletes the consumer when that fails:
// a closed home's records must not go on, and the login's next credential makes it again.
func (m *Manager) trimOrDelete(ctx context.Context, c loginConsumer, home closing) error {
	err := m.trim(ctx, c, home)
	if err == nil {
		return nil
	}
	m.log.Warn("consumers", "event", "home not removed from the filters, consumer deleted", "person", c.person,
		"consumer", c.name, "home", home.channel, "reason", err.Error())
	if err := m.delete(ctx, c.stream, c.name); err != nil {
		return err
	}
	m.log.Info("consumers", "event", "removed", "person", c.person, "consumer", c.name, "reason", closedReason, "by", "filter")
	return nil
}

// trim takes the home out of a console login's consumer, which keeps its position. It holds
// the person's lock and reads the consumer again under it, since a login may have made it anew
// after the sweep listed it: one that is gone or names the home no more is left alone. It
// holds the lock for half of trimTimeout at most: a stream that does not answer leaves the
// trim of the same person's consumer on another stream its time.
func (m *Manager) trim(ctx context.Context, c loginConsumer, home closing) error {
	ctx, cancel := context.WithTimeout(ctx, trimTimeout)
	defer cancel()
	unlock, err := m.lockCtx(ctx, "person\x00"+c.person)
	if err != nil {
		return fmt.Errorf("the person's logins are busy: %w", err)
	}
	defer unlock()
	ctx, cancelHeld := context.WithTimeout(ctx, trimTimeout/2)
	defer cancelHeld()
	ci, err := m.info(ctx, c.stream, c.name)
	if err != nil {
		return err
	}
	if ci == nil || !home.names(ci.Config) {
		return nil
	}
	if ci.Config.Metadata[metaPerson] != c.person || !home.trims(ci.Config) {
		return errors.New("it is no longer this person's with another home")
	}
	if err := m.updateOnly(ctx, c, home.without(ci.Config)); err != nil {
		return err
	}
	m.log.Info("consumers", "event", "home removed from the filters", "person", c.person, "consumer", c.name,
		"home", home.channel, "reason", closedReason)
	return nil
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

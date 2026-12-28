package consumers

import (
	"context"
	"errors"
	"fmt"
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

// trimAll takes the home out of the consumers of stream, all at once, so that one busy
// login holds up no other. A failure does not stop the others; the errors come back joined.
func (m *Manager) trimAll(ctx context.Context, stream string, cis []*nats.ConsumerInfo, home closing) error {
	errs := make([]error, len(cis))
	var wg sync.WaitGroup
	for i, ci := range cis {
		wg.Add(1)
		go func() { defer wg.Done(); errs[i] = m.trimOrDelete(ctx, stream, ci, home) }()
	}
	wg.Wait()
	return errors.Join(errs...)
}

// trimOrDelete takes the home out of one consumer and deletes the consumer when that fails:
// a closed home's records must not go on, and the login's next credential makes it again.
func (m *Manager) trimOrDelete(ctx context.Context, stream string, ci *nats.ConsumerInfo, home closing) error {
	person := ci.Config.Metadata[metaPerson]
	err := m.trim(ctx, stream, ci.Name, person, home)
	if err == nil {
		return nil
	}
	m.log.Warn("consumers", "event", "home not removed from the filters, consumer deleted", "person", person,
		"consumer", ci.Name, "home", home.channel, "reason", err.Error())
	if err := m.delete(ctx, stream, ci.Name); err != nil {
		return err
	}
	m.log.Info("consumers", "event", "removed", "person", person, "consumer", ci.Name, "reason", closedReason, "by", "filter")
	return nil
}

// trim takes the home out of a console login's consumer: its filters and the channels in its
// metadata, so that the login's next renewal without the home finds it the same (samePerson)
// and keeps it. It holds the person's lock and reads the consumer again under it, since a login
// may have made it anew after the sweep listed it: one that is gone or names the home no more
// is left alone.
func (m *Manager) trim(ctx context.Context, stream, name, person string, home closing) error {
	ctx, cancel := context.WithTimeout(ctx, trimTimeout)
	defer cancel()
	unlock, err := m.lockCtx(ctx, "person\x00"+person)
	if err != nil {
		return fmt.Errorf("the person's logins are busy: %w", err)
	}
	defer unlock()
	ci, err := m.info(ctx, stream, name)
	if err != nil {
		return err
	}
	if ci == nil || !home.names(ci.Config) {
		return nil
	}
	if ci.Config.Metadata[metaPerson] != person || !home.trims(ci.Config) {
		return errors.New("it is no longer this person's with another home")
	}
	cfg := ci.Config
	cfg.FilterSubject, cfg.FilterSubjects = "", home.others(cfg)
	if chs, ok := cfg.Metadata[metaChannels]; ok {
		cfg.Metadata[metaChannels] = strings.Join(
			slices.DeleteFunc(strings.Split(chs, ","), func(ch string) bool { return ch == home.channel }), ",")
	}
	if err := m.updateOnly(ctx, stream, name, cfg); err != nil {
		return err
	}
	m.log.Info("consumers", "event", "home removed from the filters", "person", person, "consumer", name,
		"home", home.channel, "reason", closedReason)
	return nil
}

// updateOnly updates a consumer in place, with its position. The client's UpdateConsumer names
// no action, so it would make a consumer that is gone; this one leaves it gone, without an error.
func (m *Manager) updateOnly(ctx context.Context, stream, name string, cfg nats.ConsumerConfig) error {
	req := struct {
		Stream string              `json:"stream_name"`
		Config nats.ConsumerConfig `json:"config"`
		Action string              `json:"action"`
	}{stream, cfg, "update"}
	err := m.api(ctx, "$JS.API.CONSUMER.CREATE."+stream+"."+name, req, nil)
	if err == nil || isAPI(err, errConsumerDoesNotExist) || isAPI(err, errConsumerNotFound) {
		return nil
	}
	return fmt.Errorf("update consumer %s: %w", name, err)
}

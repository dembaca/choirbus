package consumers

import (
	"context"
	"errors"
	"fmt"
	"time"
)

// A login sees only homes that are open when its credential is issued (RT-6.50 step 8). The
// login service reads a login's homes again once it has made the login's consumers, before the
// credential is encoded; a home that is no longer open then is taken out of what that login just
// made, here.

// TrimLogin takes homes out of the consumers one console login just made: its presence consumer
// (the homes' crown claims, memberships and ask records), its goals and its askcards consumer.
// Each is updated in place under the person's lock, as the sweep's trim does, so it keeps its
// position and never goes missing from a list: the sweep of a home that closes meanwhile still
// finds it. One that reads nothing else is deleted, and so is one that cannot be read or updated,
// under the same lock (deleteAtIssue): the login is refused all the same, and its next credential
// makes the consumer again. Each consumer is deleted at most once, and all of the login's deletes
// share one budget of time (atIssueDeletes), so many homes at once hold the lock no longer than one.
// Every failure comes back joined.
func (m *Manager) TrimLogin(ctx context.Context, person, login string, homes []string) error {
	if !personRE.MatchString(person) || !personLoginRE.MatchString(login) {
		return fmt.Errorf("consumers: person %q or login %q is not valid", person, login)
	}
	unlock, err := m.lockCtx(ctx, "person\x00"+person)
	if err != nil {
		return fmt.Errorf("the person's logins are busy: %w", err)
	}
	defer unlock()
	pres, _ := PersonConsumerNames(person, login)
	cs := []loginConsumer{{PresenceStream, pres, person}}
	if m.GoalsOn() {
		cs = append(cs, loginConsumer{GoalsStream, PersonGoalsName(person, login), person})
	}
	if m.AskCardsOn() {
		cs = append(cs, loginConsumer{AskCardsStream, PersonAskCardsName(person, login), person})
	}
	dels := &atIssueDeletes{login: ctx, left: trimTimeout / 4, done: map[loginConsumer]bool{}}
	var errs []error
	for _, ch := range homes {
		if !channelRE.MatchString(ch) {
			errs = append(errs, fmt.Errorf("consumers: channel %q is not valid", ch))
			continue
		}
		home := m.closingOf(ch)
		for _, f := range m.homePresence(ch) {
			home.named[f] = true
		}
		for _, c := range cs {
			if !dels.done[c] {
				errs = append(errs, m.dropLoginHome(ctx, c, home, dels))
			}
		}
	}
	return errors.Join(errs...)
}

// atIssueReason is TrimLogin's reason in the log.
const atIssueReason = "not open when the credential was issued"

// atIssueDeletes are the deletes of one TrimLogin: the consumers done with (deleted, or whose
// delete failed) and the time left of the budget they share, a quarter of trimTimeout. Only the
// time inside the deletes counts, never a read or an update between them, and it is their own
// beyond the login's deadline, so a login whose time ran out in a read or an update still deletes.
type atIssueDeletes struct {
	login context.Context
	left  time.Duration
	done  map[loginConsumer]bool
}

// delete deletes the consumer within what is left of the budget, takes the time it took off it,
// and marks the consumer done.
func (d *atIssueDeletes) delete(m *Manager, c loginConsumer) error {
	d.done[c] = true
	ctx, cancel := context.WithTimeout(context.WithoutCancel(d.login), max(d.left, 0))
	defer cancel()
	start := time.Now()
	err := m.delete(ctx, c.stream, c.name)
	d.left -= time.Since(start)
	return err
}

// dropLoginHome takes one home out of one of a login's consumers, the person's lock held. One that
// reads nothing else is deleted, within the deletes' budget as any of them (atIssueDeletes). One it
// cannot read or update is deleted (deleteAtIssue); the error says so, and the login is refused.
func (m *Manager) dropLoginHome(ctx context.Context, c loginConsumer, home closing, dels *atIssueDeletes) error {
	ci, err := m.info(ctx, c.stream, c.name)
	if err != nil {
		return m.deleteAtIssue(c, home, err, dels)
	}
	if ci == nil || !home.names(ci.Config) {
		return nil
	}
	if ci.Config.Metadata[metaPerson] != c.person || ci.Config.Metadata[metaAgent] != "" {
		return fmt.Errorf("consumer %s %w", c.name, errNotTheirs)
	}
	if !home.trims(ci.Config) {
		return dels.delete(m, c)
	}
	if err := m.updateOnly(ctx, c, home.without(ci.Config)); err != nil {
		return m.deleteAtIssue(c, home, err, dels)
	}
	m.log.Info("consumers", "event", "home removed from the filters", "person", c.person, "consumer", c.name,
		"home", home.channel, "reason", atIssueReason)
	return nil
}

// deleteAtIssue deletes a login's consumer the trim could not trim, still under the person's lock,
// within the budget the login's deletes share (atIssueDeletes), and marks it done: the login's
// other homes do not try it again. It returns why, with the delete's failure when there is one:
// the login is refused either way.
func (m *Manager) deleteAtIssue(c loginConsumer, home closing, why error, dels *atIssueDeletes) error {
	if err := dels.delete(m, c); err != nil {
		return fmt.Errorf("%w; the delete under the lock failed: %w", why, err)
	}
	m.log.Warn("consumers", "event", "home not removed from the filters, consumer deleted", "person", c.person,
		"consumer", c.name, "home", home.channel, "under_lock", true, "reason", why.Error())
	m.log.Info("consumers", "event", "removed", "person", c.person, "consumer", c.name, "reason", atIssueReason, "by", "filter")
	return fmt.Errorf("%w; consumer %s deleted", why, c.name)
}

// DropHome deletes an agent's consumers of one home: its channel and people consumers, and its
// goals and trust consumers when their filter names the home. The login service calls it for a
// granted home that is no longer open when the agent's credential would be issued, and then
// refuses that login.
func (m *Manager) DropHome(ctx context.Context, agent, home string) error {
	if !agentRE.MatchString(agent) || !channelRE.MatchString(home) {
		return fmt.Errorf("consumers: agent or home %.64q is not valid", home)
	}
	unlock, err := m.lockCtx(ctx, agent) // within the login's deadline
	if err != nil {
		return fmt.Errorf("the agent's logins are busy: %w", err)
	}
	defer unlock()
	h := m.closingOf(home)
	cs := []named{{BusStream, agent + "_ch_" + home}, {BusStream, agent + "_hu_" + home}}
	if m.GoalsOn() {
		cs = append(cs, named{GoalsStream, agent + "_goals"})
	}
	if m.TrustOn() {
		cs = append(cs, named{TrustStream, agent + "_trust"})
	}
	var errs []error
	for _, c := range cs {
		ci, err := m.info(ctx, c.stream, c.name)
		switch {
		case err != nil:
			errs = append(errs, err)
		case ci != nil && ci.Config.Metadata[metaAgent] == agent && h.names(ci.Config):
			errs = append(errs, m.delete(ctx, c.stream, c.name))
		}
	}
	return errors.Join(errs...)
}

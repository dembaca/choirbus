package main

import (
	"context"
	"log/slog"
	"slices"
	"sync"
	"time"

	"github.com/nats-io/nats.go"
)

// renewDebounce folds the changes of a few seconds into one reconnect: a home
// made, its record, its chat id and its consumer come in a burst.
const renewDebounce = 5 * time.Second

// renewer connects the bridge again when the homes it carries differ from
// those at its last connect (#318, RT-6.36): through the login service's
// callout its credential names each carried home's rights, so a new home gets
// them and a closed one loses them. Homes waiting for a chat id
// are not carried (homes.Set.List), so the keeper's work on them never
// reconnects.
//
// The first list once the records are read is taken as the one the first
// credential holds and is renewed once (#1882): that credential was issued
// from the directory a moment earlier, so a home bound in between is in the
// list and not in the credential, and the renewal gives it its rights. The
// renewal is bounded: the list the reconnect's handler takes is the
// credential's, and the bridge compares the carried homes with that list,
// never with what the credential grants (its claims live in the server's copy,
// which the bridge cannot read), so a home the login service grants no rights
// for is asked for once and not again.
type renewer struct {
	reconnect func() error
	list      func() []string
	caughtUp  func() bool
	log       *slog.Logger
	debounce  time.Duration

	mu    sync.Mutex
	known bool     // a list is taken as the credential's
	at    []string // the carried homes at the last connect
}

// connected takes the carried homes as the new credential's (a reconnect's
// handler); before the records are read, nothing is taken.
func (r *renewer) connected() {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.caughtUp() {
		r.at, r.known = r.list(), true
	} else {
		r.known = false
	}
}

// run checks after each change of the records, debounced, until ctx ends.
func (r *renewer) run(ctx context.Context, changed <-chan struct{}) {
	var timer *time.Timer
	var fire <-chan time.Time
	defer func() {
		if timer != nil {
			timer.Stop()
		}
	}()
	for {
		select {
		case <-ctx.Done():
			return
		case <-changed:
			if fire == nil {
				timer = time.NewTimer(r.debounce)
				fire = timer.C
			}
		case <-fire:
			fire = nil
			r.check()
		}
	}
}

// holds says whether the credential holds a home's rights (#1195): a home the
// last connect did not carry gets them only with the reconnect this renewer
// makes, so its reader waits for that instead of touching its consumer
// without the right (a Publish Violation in NATS's log for every new home).
// Before a list is taken as the credential's, every home counts as held: the
// first credential was issued from the directory a moment before.
func (r *renewer) holds(home string) bool {
	if r == nil {
		return true
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	return !r.known || slices.Contains(r.at, home)
}

// check reconnects when the carried homes are not the credential's: once for
// the first list, since the first credential was issued from the directory
// before those records were read (#1882), and after that at every change.
func (r *renewer) check() {
	if !r.caughtUp() {
		return
	}
	now := r.list()
	r.mu.Lock()
	if !r.known {
		r.at, r.known = now, true
		r.mu.Unlock()
		// A home bound between the credential and this list is in it and not in
		// the credential: one renewal gives every carried home its rights.
		if len(now) > 0 {
			r.renew("bridge: the first list of homes; connecting again so a home bound since the credential was issued gets its rights",
				"homes", now)
		}
		return
	}
	same := slices.Equal(now, r.at)
	before := r.at
	r.mu.Unlock()
	if same {
		return
	}
	r.renew("bridge: the carried homes changed; connecting again for their rights", "homes", now, "before", before)
}

// renew connects again, saying why, so the login service issues the credential
// from the directory as it is now. A failed reconnect is only logged: the list
// it was for is taken already, so neither caller asks for it again before the
// carried homes change again.
func (r *renewer) renew(why string, args ...any) {
	r.log.Info(why, args...)
	if err := r.reconnect(); err != nil {
		r.log.Warn("bridge: the reconnect for the homes' rights failed", "error", err)
	}
}

// newRenewer is the renewer of a connection and a home set.
func newRenewer(nc *nats.Conn, list func() []string, caughtUp func() bool, log *slog.Logger) *renewer {
	return &renewer{reconnect: nc.ForceReconnect, list: list, caughtUp: caughtUp, log: log, debounce: renewDebounce}
}

// renewOnHomes wires a renewer to the connection: it runs until ctx ends. Each
// reconnect also wakes the homes waiting to try again or for their rights.
func renewOnHomes(ctx context.Context, nc *nats.Conn, r *renewer, changed <-chan struct{}, woke *reconnects) {
	nc.SetReconnectHandler(func(*nats.Conn) {
		r.connected()
		woke.fire()
	})
	r.run(ctx, changed)
}

// reconnects tells the homes' readers that the bridge connected again (#318,
// RT-6.36 step 9). A new home starts as soon as its record lists it, a few
// seconds before the reconnect brings its rights, so its reader may stop on a
// missing right; it then tries again at the reconnect, not only after
// carrierRetry. A nil reconnects never fires.
type reconnects struct {
	mu sync.Mutex
	ch chan struct{}
}

// next is closed at the next reconnect.
func (w *reconnects) next() <-chan struct{} {
	if w == nil {
		return nil
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.ch == nil {
		w.ch = make(chan struct{})
	}
	return w.ch
}

// fire wakes whoever waits on next.
func (w *reconnects) fire() {
	if w == nil {
		return
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.ch != nil {
		close(w.ch)
		w.ch = nil
	}
}

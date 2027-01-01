package main

import (
	"context"
	"log/slog"
	"slices"
	"sync"
	"testing"
	"time"
)

// #318, RT-6.36: the bridge connects again when its carried homes change, once
// per burst of changes, never before the records are read, and takes the first
// list once they are read as its first credential's, renewed once (#1882).
func TestTheBridgeConnectsAgainWhenItsHomesChange(t *testing.T) {
	var mu sync.Mutex
	homes, caught, reconnects := []string{}, false, 0
	r := &renewer{
		reconnect: func() error { mu.Lock(); reconnects++; mu.Unlock(); return nil },
		list:      func() []string { mu.Lock(); defer mu.Unlock(); return slices.Clone(homes) },
		caughtUp:  func() bool { mu.Lock(); defer mu.Unlock(); return caught },
		log:       slog.New(slog.DiscardHandler), debounce: 20 * time.Millisecond,
	}
	changed := make(chan struct{}, 1)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); r.run(ctx, changed) }()
	set := func(h []string, c bool) {
		mu.Lock()
		homes, caught = h, c
		mu.Unlock()
		changed <- struct{}{}
		time.Sleep(80 * time.Millisecond)
	}
	count := func() int { mu.Lock(); defer mu.Unlock(); return reconnects }

	set([]string{"dev"}, false) // not read yet: nothing
	if count() != 0 {
		t.Fatalf("a reconnect before the records were read: %d", count())
	}
	set([]string{"dev"}, true) // read: the first list, renewed once
	if count() != 1 {
		t.Fatalf("no renewal for the first list: %d", count())
	}
	set([]string{"dev", "ops"}, true) // a new home
	if count() != 2 {
		t.Fatalf("no reconnect for a new home: %d", count())
	}
	r.connected() // the reconnect's handler takes the new list
	set([]string{"dev", "ops"}, true)
	if count() != 2 {
		t.Fatalf("a reconnect without a change: %d", count())
	}
	set([]string{"ops"}, true) // a closed home loses its rights too
	if count() != 3 {
		t.Fatalf("no reconnect for a closed home: %d", count())
	}
	// A burst within the debounce: one reconnect.
	r.connected()
	mu.Lock()
	homes = []string{"a", "ops"}
	mu.Unlock()
	changed <- struct{}{}
	mu.Lock()
	homes = []string{"a", "b", "ops"}
	mu.Unlock()
	changed <- struct{}{}
	time.Sleep(100 * time.Millisecond)
	if count() != 4 {
		t.Fatalf("a burst gave %d reconnects in all, want 4", count())
	}
	cancel()
	<-done
}

// #318, RT-6.36 step 9, #1882: the first list once the records are read is
// taken as the first credential's — a bridge carrying no home then has nothing
// to renew for — and a reconnect before the records are read takes nothing.
func TestTheFirstListIsTakenAsTheFirstCredentials(t *testing.T) {
	var mu sync.Mutex
	homes, caught, reconnects := []string{}, false, 0
	r := &renewer{
		reconnect: func() error { mu.Lock(); reconnects++; mu.Unlock(); return nil },
		list:      func() []string { mu.Lock(); defer mu.Unlock(); return slices.Clone(homes) },
		caughtUp:  func() bool { mu.Lock(); defer mu.Unlock(); return caught },
		log:       slog.New(slog.DiscardHandler), debounce: time.Millisecond,
	}
	count := func() int { mu.Lock(); defer mu.Unlock(); return reconnects }

	r.connected() // a reconnect before the records are read takes no list
	r.check()
	if count() != 0 {
		t.Fatalf("a reconnect before the records were read: %d", count())
	}
	mu.Lock()
	caught = true
	mu.Unlock()
	r.check() // the first list, no home in it: taken, and nothing to renew for
	r.check()
	if count() != 0 {
		t.Fatalf("a renewal for a list of no homes: %d", count())
	}
	mu.Lock()
	homes = []string{"dev", "ops"}
	mu.Unlock()
	r.check() // the next change brings every carried home's rights
	if count() != 1 {
		t.Fatalf("no reconnect at the next change: %d", count())
	}
}

// #1882, RT-6.36 step 9: a home bound between the credential and the first
// list of homes. The credential was issued from the directory a moment before
// the records were read, so a home bound in between is in that list and not in
// the credential. The renewer renews once for the first list, so the home gets
// its rights instead of waiting for the next change of the carried homes or
// for the credential's hour; a list the login service cannot grant is not
// asked for again: the renewal's handler takes it as the credential's, so the
// next check finds nothing changed and no loop follows.
func TestAHomeBoundBetweenTheCredentialAndTheFirstListGetsItsRights(t *testing.T) {
	var mu sync.Mutex
	homes, caught, reconnects := []string{"dev"}, false, 0
	r := &renewer{
		reconnect: func() error { mu.Lock(); reconnects++; mu.Unlock(); return nil },
		list:      func() []string { mu.Lock(); defer mu.Unlock(); return slices.Clone(homes) },
		caughtUp:  func() bool { mu.Lock(); defer mu.Unlock(); return caught },
		log:       slog.New(slog.DiscardHandler), debounce: time.Millisecond,
	}
	count := func() int { mu.Lock(); defer mu.Unlock(); return reconnects }
	set := func(h []string, c bool) {
		mu.Lock()
		homes, caught = h, c
		mu.Unlock()
	}

	r.connected() // the start's own connect: the records are not read, nothing is taken
	r.check()
	if count() != 0 {
		t.Fatalf("a reconnect before the records were read: %d", count())
	}
	set([]string{"dev", "bound-meanwhile"}, true) // the binding came after the credential
	r.check()
	if count() != 1 {
		t.Fatalf("no renewal for the first list: %d, so a home bound meanwhile waits for the next change or the credential's hour", count())
	}
	if !r.holds("bound-meanwhile") {
		t.Fatal("the home bound meanwhile is not held after the first list; its reader would wait")
	}
	r.connected() // the renewal's handler: the list is the credential's
	r.check()
	if count() != 1 {
		t.Fatalf("a renewal without a change: %d", count())
	}
	set([]string{"dev", "bound-meanwhile", "pinned"}, true) // a home the login service does not grant
	r.check()
	if count() != 2 {
		t.Fatalf("no renewal for a new carried home: %d", count())
	}
	r.connected() // the renewal granted nothing new: the same list comes back
	r.check()
	if count() != 2 {
		t.Fatalf("a home the login service cannot grant is asked for again: %d", count())
	}
}

// #1195, RT-6.36 step 9: the renewer says which homes the credential holds: every home before a
// list is taken, then those of the last connect only.
func TestTheRenewerSaysWhichHomesTheCredentialHolds(t *testing.T) {
	var mu sync.Mutex
	homes := []string{"dev"}
	r := &renewer{reconnect: func() error { return nil },
		list:     func() []string { mu.Lock(); defer mu.Unlock(); return slices.Clone(homes) },
		caughtUp: func() bool { return true }, log: slog.New(slog.DiscardHandler)}
	if !r.holds("ops") {
		t.Fatal("before a list is taken every home counts as held")
	}
	r.check() // the first list: the credential's
	if !r.holds("dev") || r.holds("ops") {
		t.Fatal("after the first list only its homes are held")
	}
	mu.Lock()
	homes = []string{"dev", "ops"}
	mu.Unlock()
	r.check() // a new home: a reconnect, not yet connected
	if r.holds("ops") {
		t.Fatal("ops held before the connect that brings its rights")
	}
	r.connected()
	if !r.holds("ops") {
		t.Fatal("ops not held after the connect")
	}
	var none *renewer
	if !none.holds("x") {
		t.Fatal("a nil renewer holds every home")
	}
}

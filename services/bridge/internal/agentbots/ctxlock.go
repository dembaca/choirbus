package agentbots

import (
	"context"
	"sync"
)

// ctxMutex is a mutex whose Lock may end with a context (LockCtx): a request
// worker's wait for the reader's lock ends with its request (RT-6.67 step 11).
// The zero value is unlocked.
type ctxMutex struct {
	once sync.Once
	ch   chan struct{}
}

func (m *ctxMutex) c() chan struct{} {
	m.once.Do(func() { m.ch = make(chan struct{}, 1) })
	return m.ch
}

// Lock waits for the lock.
func (m *ctxMutex) Lock() { m.c() <- struct{}{} }

// LockCtx waits for the lock until ctx ends, then answers ctx's error.
func (m *ctxMutex) LockCtx(ctx context.Context) error {
	select {
	case m.c() <- struct{}{}:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// TryLock takes the lock only when it is free.
func (m *ctxMutex) TryLock() bool {
	select {
	case m.c() <- struct{}{}:
		return true
	default:
		return false
	}
}

// Unlock frees the lock.
func (m *ctxMutex) Unlock() { <-m.c() }

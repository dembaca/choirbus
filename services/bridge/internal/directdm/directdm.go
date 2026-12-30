// Package directdm opens a bot's direct channel to a Mattermost user one call
// at a time per (bot, user), and posts into a channel just opened with one
// retry after a 403 (RT-6.13 step 7, RT-6.47, #1740). The user is a person for
// a permission prompt (RT-6.13 step 7) and another agent's bot for a relayed
// DM (RT-6.47): the DM relay carries a bot-less session's DMs to agents' bots,
// never to people.
//
// Two concurrent POST /api/v4/channels/direct for a pair with no channel yet
// race inside Mattermost; a post into the channel right after the losing call
// was refused with 403 in the lab (presumed: a per-user channel-membership
// cache the losing path leaves stale). One call at a time per pair avoids the
// race: the second call finds the channel the first one made. The retry covers
// a race this bridge does not see (another bridge, a person's own client).
package directdm

import (
	"context"
	"errors"
	"net/http"
	"sync"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/mm"
)

// Opener is the one call this package serializes (mm.Client.DirectChannel).
// Its dynamic type must be comparable (a pointer, as every bot is): it is part
// of the lock's key.
type Opener interface {
	DirectChannel(ctx context.Context, otherUserID string) (string, error)
}

// Wait bounds how long a call waits for another call to the same pair before
// it goes ahead unserialized: a hung Mattermost call holds the others to that
// user this long at most. With RetryAfter it stays well inside the 5 s a host
// waits for a relayed DM's answer (REQUEST_SEC in the MCP server), and the 35 s
// for a permission prompt's (PROMPT_SEC).
const Wait = 2 * time.Second

// RetryAfter is the pause before the one retry of a post refused with 403.
var RetryAfter = time.Second

type key struct {
	bot  Opener
	user string
}

// entry is one pair's lock: sem holds a token while a call is in flight;
// refs counts its holder and its waiters, and the entry goes at zero.
type entry struct {
	sem  chan struct{}
	refs int
}

// Locks serializes DirectChannel per (bot, user). The zero value is ready
// and waits Wait; an entry lives only while someone holds or waits for it.
type Locks struct {
	Wait time.Duration // 0: Wait

	mu sync.Mutex
	m  map[key]*entry
}

var shared Locks

// Open is DirectChannel through the locks the permission prompts and the DM
// relay share: one lock per (bot, user), whichever of the two opens it.
func Open(ctx context.Context, bot Opener, user string) (string, error) {
	return shared.Open(ctx, bot, user)
}

// Open calls bot.DirectChannel(ctx, user) while no other call of this Locks
// for the same bot and user is in flight. It waits at most l.Wait for one,
// then calls anyway; when ctx ends first it returns ctx's error uncalled.
// Calls for another user or another bot never wait.
func (l *Locks) Open(ctx context.Context, bot Opener, user string) (string, error) {
	k := key{bot, user}
	e := l.join(k)
	defer l.leave(k, e)
	held, err := l.acquire(ctx, e)
	if err != nil {
		return "", err
	}
	if held {
		defer func() { <-e.sem }()
	}
	return bot.DirectChannel(ctx, user)
}

func (l *Locks) join(k key) *entry {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.m == nil {
		l.m = map[key]*entry{}
	}
	e := l.m[k]
	if e == nil {
		e = &entry{sem: make(chan struct{}, 1)}
		l.m[k] = e
	}
	e.refs++
	return e
}

func (l *Locks) leave(k key, e *entry) {
	l.mu.Lock()
	defer l.mu.Unlock()
	e.refs--
	if e.refs == 0 {
		delete(l.m, k)
	}
}

// acquire takes e's token (held true), or gives up waiting after the bound
// (held false, go ahead), or returns ctx's error.
func (l *Locks) acquire(ctx context.Context, e *entry) (held bool, err error) {
	wait := l.Wait
	if wait <= 0 {
		wait = Wait
	}
	t := time.NewTimer(wait)
	defer t.Stop()
	select {
	case e.sem <- struct{}{}:
		return true, nil
	case <-ctx.Done():
		return false, ctx.Err()
	case <-t.C:
		return false, nil
	}
}

// size is the number of live entries (tests).
func (l *Locks) size() int {
	l.mu.Lock()
	defer l.mu.Unlock()
	return len(l.m)
}

// PostOpened runs post, the first post into a direct channel Open just gave,
// and after a 403 (*mm.StatusError) once more into the same channel, RetryAfter
// later; no lock is held meanwhile. A second 403 is a real no and returned, as
// is every other error at once; ctx ending in the pause returns the 403.
func PostOpened(ctx context.Context, post func() (string, error)) (string, error) {
	id, err := post()
	if !forbidden(err) {
		return id, err
	}
	t := time.NewTimer(RetryAfter)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return "", err
	case <-t.C:
	}
	return post()
}

func forbidden(err error) bool {
	var se *mm.StatusError
	return errors.As(err, &se) && se.Status == http.StatusForbidden
}

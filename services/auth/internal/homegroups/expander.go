package homegroups

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"sync"
	"time"
)

const (
	// CacheFor is how long a group's members, read from the realm, are reused (ADR-043 point 7).
	CacheFor = 60 * time.Second
	// MaxGroupMembers bounds one group's direct members; a larger group is not read (unread, not
	// cut short), like directory.MaxMembers bounds a home's members.
	MaxGroupMembers = 1000
	// MaxMemberGroup bounds the bus's member group (CB_AUTH_MEMBER_GROUP), read page by page: every
	// member of the bus is in it, so it is far larger than a home's group. Past it no home's group
	// people are read (groups_unread), never a list cut short.
	MaxMemberGroup = 50000
	cacheMax       = 512
)

// ErrNoGroup: the realm has no group at that path (group-by-path answered 404).
var ErrNoGroup = errors.New("no such group in the realm")

// ErrTooMany: the group has more direct members than its bound (MaxGroupMembers, MaxMemberGroup).
var ErrTooMany = errors.New("more direct members than the bound")

// Realm reads a group's direct members by its full path, as user ids (`sub`s), enabled users only:
// the realm client's view-users right (realm.Client). Never a subgroup's members. GroupMembers reads
// a home's group up to MaxGroupMembers, MemberGroupMembers the member group page by page up to
// MaxMemberGroup; past its bound each is ErrTooMany.
type Realm interface {
	GroupMembers(ctx context.Context, path string) ([]string, error)
	MemberGroupMembers(ctx context.Context, path string) ([]string, error)
}

// Expander gives a home group's people for the bridge's answer and the owner's view (ADR-043
// point 7): the group's direct members who are also direct members of the bus's member group
// (CB_AUTH_MEMBER_GROUP), by user id. Both reads are cached alike for CacheFor; a failed read is
// an error, never a shorter list, and is not cached.
type Expander struct {
	realm  Realm
	member string
	now    func() time.Time

	mu    sync.Mutex
	cache map[string]cached
}

type cached struct {
	subs []string
	at   time.Time
}

// NewExpander reads through r; memberGroup is CB_AUTH_MEMBER_GROUP as set (a short name is read as
// the top-level group).
func NewExpander(r Realm, memberGroup string) *Expander {
	return &Expander{realm: r, member: MemberGroupPath(memberGroup), now: time.Now, cache: map[string]cached{}}
}

// SetClock sets the clock (tests).
func (e *Expander) SetClock(now func() time.Time) { e.now = now }

// MemberGroup is the member group's path as the Expander reads it.
func (e *Expander) MemberGroup() string { return e.member }

// GroupMembers are the path's direct members who are also in the bus's member group, sorted.
func (e *Expander) GroupMembers(ctx context.Context, path string) ([]string, error) {
	if err := CheckPath(path); err != nil {
		return nil, err
	}
	in, err := e.read(ctx, path, false)
	if err != nil {
		return nil, fmt.Errorf("group %q: %w", path, err)
	}
	members, err := e.memberGroup(ctx)
	if err != nil {
		return nil, fmt.Errorf("the member group %q: %w", e.member, err)
	}
	out := slices.DeleteFunc(slices.Clone(in), func(sub string) bool {
		_, ok := slices.BinarySearch(members, sub)
		return !ok
	})
	return out, nil
}

// CheckMemberGroup proves at the start that the member group is a group of the realm (the
// reviewer's first build point): token.InGroup takes a short name, which may be a role, and then
// group-by-path finds nothing and every home's group people stay unread for good. It answers the
// member group's size, for the start's log beside MaxMemberGroup.
func (e *Expander) CheckMemberGroup(ctx context.Context) (int, error) {
	if err := CheckPath(e.member); err != nil {
		return 0, fmt.Errorf("CB_AUTH_MEMBER_GROUP read as %q: %w", e.member, err)
	}
	subs, err := e.memberGroup(ctx)
	if err != nil {
		return 0, fmt.Errorf("CB_AUTH_MEMBER_GROUP read as the group %q: %w", e.member, err)
	}
	return len(subs), nil
}

// memberGroup is the member group's people; past MaxMemberGroup it says so in the log, since then
// no home's group people reach the bridge.
func (e *Expander) memberGroup(ctx context.Context) ([]string, error) {
	subs, err := e.read(ctx, e.member, true)
	if errors.Is(err, ErrTooMany) {
		slog.Warn("homegroups: the member group has more direct members than its bound, so no home's group people reach the bridge (groups_unread)",
			"member_group", e.member, "bound", MaxMemberGroup)
	}
	return subs, err
}

// read is the realm's answer for one path, a home's group or the member group, within its bound.
func (e *Expander) read(ctx context.Context, path string, member bool) ([]string, error) {
	bound, fetch := MaxGroupMembers, e.realm.GroupMembers
	if member {
		bound, fetch = MaxMemberGroup, e.realm.MemberGroupMembers
	}
	subs, err := e.cachedRead(ctx, path, within(fetch, bound))
	if err == nil && len(subs) > bound { // cached by the other read of the same path
		return nil, ErrTooMany
	}
	return subs, err
}

// fetcher is one of the Realm's two reads.
type fetcher func(ctx context.Context, path string) ([]string, error)

// within is fetch refusing an answer of more than bound, counted as the realm gave it, so that no
// list over its bound is cached.
func within(fetch fetcher, bound int) fetcher {
	return func(ctx context.Context, path string) ([]string, error) {
		subs, err := fetch(ctx, path)
		if err == nil && len(subs) > bound {
			return nil, ErrTooMany
		}
		return subs, err
	}
}

// cachedRead is fetch's answer for path, from the cache while it is fresh.
func (e *Expander) cachedRead(ctx context.Context, path string, fetch fetcher) ([]string, error) {
	now := e.now()
	e.mu.Lock()
	c, ok := e.cache[path]
	e.mu.Unlock()
	if ok && now.Sub(c.at) < CacheFor {
		return c.subs, nil
	}
	subs, err := fetch(ctx, path)
	if err != nil {
		return nil, err
	}
	subs = slices.Clone(subs)
	slices.Sort(subs)
	subs = slices.Compact(subs)
	e.mu.Lock()
	if len(e.cache) >= cacheMax {
		clear(e.cache)
	}
	e.cache[path] = cached{subs: subs, at: now}
	e.mu.Unlock()
	return subs, nil
}

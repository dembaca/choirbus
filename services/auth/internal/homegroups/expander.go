package homegroups

import (
	"context"
	"errors"
	"fmt"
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
	cacheMax        = 512
)

// ErrNoGroup: the realm has no group at that path (group-by-path answered 404).
var ErrNoGroup = errors.New("no such group in the realm")

// ErrTooMany: the group has more direct members than MaxGroupMembers.
var ErrTooMany = errors.New("more direct members than the bound")

// Realm reads a group's direct members by its full path, as user ids (`sub`s): the realm client's
// view-users right (realm.Client.GroupMembers). Never a subgroup's members.
type Realm interface {
	GroupMembers(ctx context.Context, path string) ([]string, error)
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
	in, err := e.read(ctx, path)
	if err != nil {
		return nil, fmt.Errorf("group %q: %w", path, err)
	}
	members, err := e.read(ctx, e.member)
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
// group-by-path finds nothing and every home's group people stay unread for good.
func (e *Expander) CheckMemberGroup(ctx context.Context) error {
	if err := CheckPath(e.member); err != nil {
		return fmt.Errorf("CB_AUTH_MEMBER_GROUP read as %q: %w", e.member, err)
	}
	if _, err := e.read(ctx, e.member); err != nil {
		return fmt.Errorf("CB_AUTH_MEMBER_GROUP read as the group %q: %w", e.member, err)
	}
	return nil
}

// read is the realm's answer for one path, from the cache while it is fresh.
func (e *Expander) read(ctx context.Context, path string) ([]string, error) {
	now := e.now()
	e.mu.Lock()
	c, ok := e.cache[path]
	e.mu.Unlock()
	if ok && now.Sub(c.at) < CacheFor {
		return c.subs, nil
	}
	subs, err := e.realm.GroupMembers(ctx, path)
	if err != nil {
		return nil, err
	}
	if len(subs) > MaxGroupMembers {
		return nil, ErrTooMany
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

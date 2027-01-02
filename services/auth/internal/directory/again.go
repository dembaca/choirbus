package directory

import (
	"context"
	"slices"
	"sync"
)

// LoginHomes are a console login's homes as its first read gave them (RT-6.50 step 8): the
// channels it sees (Visible), those whose goal records it reads (Readable), a member's sphere
// (Sphere), and those of its answer right (Answerable) and its trust right (Trust). NoRecord are
// the homes the trust index gave that the first read kept for want of a record (WithNoRecord).
type LoginHomes struct {
	Visible, Readable, Sphere, Answerable, Trust []string
	Wish                                         []string // the homes of the role wish's targets (WishTargets)
	NoRecord                                     []string
}

// NoRecord notes, during a login's first read, the homes the trust index gave that it kept for
// want of a record (Persons.open), so that the second read keeps them on the same ground and on
// no other.
type NoRecord struct {
	mu    sync.Mutex
	homes []string
}

type noRecordKey struct{}

// WithNoRecord returns a context whose reads note the homes kept for want of a record.
func WithNoRecord(ctx context.Context) (context.Context, *NoRecord) {
	n := &NoRecord{}
	return context.WithValue(ctx, noRecordKey{}, n), n
}

// Homes are the noted homes, sorted.
func (n *NoRecord) Homes() []string {
	n.mu.Lock()
	defer n.mu.Unlock()
	return slices.Compact(slices.Sorted(slices.Values(n.homes)))
}

// noteNoRecord notes name where the context asks for it, and returns it.
func noteNoRecord(ctx context.Context, name string) string {
	if n, ok := ctx.Value(noRecordKey{}).(*NoRecord); ok {
		n.mu.Lock()
		n.homes = append(n.homes, name)
		n.mu.Unlock()
	}
	return name
}

// Again is a console login's second read (RT-6.50 step 8): a login sees only homes that are open
// when its credential is issued. It reads the record of each home of the first read once, never a
// listing nor the trust index, and keeps the homes the same rule as the first read still gives:
// belongs for a membership (Readable by Who.reads, Sphere by Who.inSphere, with the home's group
// record where groups count) and openHome for a home the trust index gave (Visible beyond
// Readable, Answerable, Trust; Trust also holds the homes the person owns or belongs to, kept while
// open, their membership not read again), and for a home of the role wish an open home the person (Who.Sub)
// still owns, as WishTargets reads it. It only takes away: a home is never added. A home without a
// record is kept only where the first read kept it for want of one (NoRecord): one that had a
// record then and has none now is not open. A read that fails is the error.
func (p Persons) Again(ctx context.Context, who Who, first LoginHomes) (LoginHomes, error) {
	recs, err := p.records(ctx, slices.Concat(first.Visible, first.Readable, first.Sphere, first.Answerable, first.Trust, first.Wish))
	if err != nil {
		return LoginHomes{}, err
	}
	open := func(h string) (bool, error) {
		c, ok := recs[h]
		if !ok {
			return slices.Contains(first.NoRecord, h), nil
		}
		return openHome(c), nil
	}
	member := func(in func(Channel) bool) func(string) (bool, error) {
		return func(h string) (bool, error) {
			c, ok := recs[h]
			if !ok {
				return false, nil
			}
			via, err := false, error(nil)
			if openHome(c) && !in(c) {
				via, err = p.Store.viaGroup(ctx, c, who)
			}
			return belongs(c, in, via), err
		}
	}
	var out LoginHomes
	if out.Readable, err = keepIf(first.Readable, member(who.reads)); err != nil {
		return LoginHomes{}, err
	}
	if out.Sphere, err = keepIf(first.Sphere, member(who.inSphere)); err != nil {
		return LoginHomes{}, err
	}
	out.Answerable, _ = keepIf(first.Answerable, open)
	out.Trust, _ = keepIf(first.Trust, open)
	out.Wish, _ = keepIf(first.Wish, func(h string) (bool, error) {
		c, ok := recs[h]
		return ok && c.Owner == who.Sub && openHome(c), nil
	})
	// Visible is Readable and the homes the trust index opened: one of Readable stays as Readable
	// does, the others as long as they are open
	out.Visible, _ = keepIf(first.Visible, func(h string) (bool, error) {
		if slices.Contains(first.Readable, h) {
			return slices.Contains(out.Readable, h), nil
		}
		return open(h)
	})
	return out, nil
}

// records reads each named home's record once: those with a record, by name. A name that is no
// channel token has none.
func (p Persons) records(ctx context.Context, names []string) (map[string]Channel, error) {
	out := map[string]Channel{}
	for _, name := range slices.Compact(slices.Sorted(slices.Values(names))) {
		if checkChannel(name) != nil {
			continue
		}
		c, _, ok, err := p.Store.Channel(ctx, name)
		if err != nil {
			return nil, err
		}
		if ok {
			out[name] = c
		}
	}
	return out, nil
}

// keepIf keeps the names for which keep says yes, in their order; the first error ends it.
func keepIf(names []string, keep func(string) (bool, error)) ([]string, error) {
	var out []string
	for _, n := range names {
		ok, err := keep(n)
		if err != nil {
			return nil, err
		}
		if ok {
			out = append(out, n)
		}
	}
	return out, nil
}

package directory

// A home's Keycloak groups (ADR-043, RT-6.61): a record of their own, homegroups.<home>, beside
// the channel record, so a login service before 0.132.0, which rewrites a channel record without
// the fields it does not know, never drops them; it never reads or writes a key it does not know.

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
)

const homeGroupsPrefix = "homegroups."

// MaxHomeGroups bounds the groups one home names.
const MaxHomeGroups = 16

// ErrUnreadableGroups: a home's group record is there but cannot be read as one (a value of another
// kind at its key, #247). It grants nothing through groups for that home only; an administrator
// replaces it over its revision (RT-6.61).
var ErrUnreadableGroups = errors.New("the home's group record is unreadable")

// GroupReadTimeout bounds the reads of a home's group people for the bridge's answer (the realm and
// each person's identity): the bridge waits 5 s for the whole answer, so a slow Keycloak must leave
// it time to carry the direct members with groups_unread (RT-6.61 step 7).
const GroupReadTimeout = 2 * time.Second

// HomeGroups is the record of a home's groups. Each group names the home's owner it was set under:
// it counts only while that person owns the home (a handover stops it at once, without a second
// write), only while the home is open (not halted, retired or offered) and only while the
// operator allows its path (Counting).
type HomeGroups struct {
	Name   string      `json:"name"`
	Groups []HomeGroup `json:"groups"`
}

// HomeGroup is one group of a home: its full path, the owner's `sub` it was set under, who wrote it
// (that owner or an administrator) and when.
type HomeGroup struct {
	Path  string    `json:"path"`
	Owner string    `json:"owner"`
	By    string    `json:"by"`
	At    time.Time `json:"at"`
}

func (g *HomeGroups) ownKey(key string) bool { return g.Name != "" && homeGroupsPrefix+g.Name == key }

// strict: every reader knows all of the record's fields, so a record of another kind pushed onto
// its key (#247) is refused by its unknown fields.
func (*HomeGroups) strict() {}

// GroupReader is a home group's people (homegroups.Expander): its direct members who are also in
// the bus's member group, by `sub`. A failed read is an error, never a shorter list.
type GroupReader interface {
	GroupMembers(ctx context.Context, path string) ([]string, error)
}

// Who is a person as one login presents them (ADR-043 point 5): the `sub` and the group claim of
// the token at hand. The groups grant only from that claim, never from stored state.
type Who struct {
	Sub   string
	Claim []string
}

// UseHomeGroups sets the operator's allowed groups (nil: none, no home's group counts) and the
// realm read of a group's people (nil: none, the bridge's answer says groups_unread). Called once
// before the store serves.
func (s *Store) UseHomeGroups(a *homegroups.Allowed, r GroupReader) {
	s.allowed, s.people = a, r
}

// AllowedGroups is the operator's allowed groups, nil for none.
func (s *Store) AllowedGroups() *homegroups.Allowed { return s.allowed }

// ReadsGroupPeople says whether the store can read a group's people (the realm client is set).
func (s *Store) ReadsGroupPeople() bool { return s.people != nil }

// HomeGroups reads a home's group record; false when there is none. A value at its key that is no
// such record is ErrUnreadableGroups, found, with the value's revision, so that an administrator
// can replace it over that revision (RT-6.61).
func (s *Store) HomeGroups(ctx context.Context, name string) (HomeGroups, uint64, bool, error) {
	var g HomeGroups
	if err := checkChannel(name); err != nil {
		return g, 0, false, err
	}
	key := homeGroupsPrefix + name
	rev, ok, err := s.get(ctx, key, &g)
	if errors.Is(err, ErrNotRecord) || errors.Is(err, errUndecodable) {
		return HomeGroups{}, s.revisionOf(ctx, key), true, fmt.Errorf("%w: %w", ErrUnreadableGroups, err)
	}
	return g, rev, ok, err
}

// revisionOf is the revision of the value at key, 0 when it cannot be read.
func (s *Store) revisionOf(ctx context.Context, key string) uint64 {
	e, err := s.kv.Get(ctx, key)
	if err != nil {
		return 0
	}
	return e.Revision()
}

// PutHomeGroups writes a home's group record over revision rev (0: a new one, refused if one
// exists). Every path must pass the path rules and every `sub` the key rule; the operator's list is
// the caller's to check, for the groups it adds.
func (s *Store) PutHomeGroups(ctx context.Context, g HomeGroups, rev uint64) (uint64, error) {
	if err := checkChannel(g.Name); err != nil {
		return 0, err
	}
	if len(g.Groups) > MaxHomeGroups {
		return 0, fmt.Errorf("%w: more than %d groups", ErrBadKey, MaxHomeGroups)
	}
	for _, e := range g.Groups {
		if err := checkGroupEntry(e); err != nil {
			return 0, err
		}
	}
	return s.put(ctx, homeGroupsPrefix+g.Name, g, rev)
}

func checkGroupEntry(e HomeGroup) error {
	if err := homegroups.CheckPath(e.Path); err != nil {
		return fmt.Errorf("%w: %v", ErrBadKey, err)
	}
	if err := checkKey(e.Owner); err != nil {
		return err
	}
	return checkKey(e.By)
}

// listHomeGroups reads every home's group record, by home. A value that is no such record (one at
// another key, or one with fields of another kind) is skipped and logged, as ListChannels does
// (#247); a read that fails is an error.
func (s *Store) listHomeGroups(ctx context.Context) (map[string]HomeGroups, error) {
	keys, err := s.keysWith(ctx, homeGroupsPrefix)
	if err != nil {
		return nil, err
	}
	out := make(map[string]HomeGroups, len(keys))
	for _, k := range keys {
		var g HomeGroups
		_, ok, err := s.get(ctx, k, &g)
		switch {
		case errors.Is(err, ErrNotRecord), errors.Is(err, errUndecodable):
			slog.Warn("directory: a value is no home group record, skipped", "key", k)
		case err != nil:
			return nil, err
		case ok:
			out[g.Name] = g
		}
	}
	return out, nil
}

// GroupsOpen says whether the home's groups may grant at all: it has an owner and is neither
// halted, retired nor offered for a handover (ADR-043 point 4).
func (c Channel) GroupsOpen() bool {
	return c.Owner != "" && c.Halt == nil && c.Retired == nil && c.Offer == nil
}

// Counting are the paths of g that grant now, for the home c (the record read beside it): set under
// the home's present owner, in an open home, on the operator's list.
func (g HomeGroups) Counting(c Channel, a *homegroups.Allowed) []string {
	if !c.GroupsOpen() || g.Name != c.Name {
		return nil
	}
	var out []string
	for _, e := range g.Groups {
		if e.Owner == c.Owner && a.Allows(e.Path) {
			out = append(out, e.Path)
		}
	}
	return out
}

// Grants says whether the claim holds one of the paths that count now (exact paths only).
func (g HomeGroups) Grants(c Channel, a *homegroups.Allowed, claim []string) bool {
	return slices.ContainsFunc(g.Counting(c, a), func(p string) bool { return homegroups.Has(claim, p) })
}

// claims says whether the claim could grant through any group at all: the operator allows groups
// and the claim holds an allowed path. Without it no group record is read, so a login of someone in
// no allowed group costs no read.
func (s *Store) claims(who Who) bool {
	return s.allowed.On() && slices.ContainsFunc(who.Claim, s.allowed.Allows)
}

// viaGroup says whether the home c grants who through one of its groups. A group record that
// is unreadable (ErrUnreadableGroups) grants nothing through groups for this home only, and is
// logged once until it reads again: the other homes asked for in the same call are granted as
// usual. Any other failed read is an error, never a no.
func (s *Store) viaGroup(ctx context.Context, c Channel, who Who) (bool, error) {
	if !s.claims(who) || !c.GroupsOpen() {
		return false, nil
	}
	g, _, ok, err := s.HomeGroups(ctx, c.Name)
	if errors.Is(err, ErrUnreadableGroups) {
		s.noteUnreadable(c.Name, err)
		return false, nil
	}
	if err != nil {
		return false, err
	}
	s.unreadGroups.Delete(c.Name)
	return ok && g.Grants(c, s.allowed, who.Claim), nil
}

// noteUnreadable logs that the home's group record could not be read, once until it reads again.
func (s *Store) noteUnreadable(home string, err error) {
	if _, logged := s.unreadGroups.LoadOrStore(home, struct{}{}); !logged {
		slog.Warn("directory: a home's group record is unreadable: its groups grant nothing until an administrator replaces it (authd dir group)",
			"home", home, "reason", err.Error())
	}
}

// groupHomes are the homes of all that grant who through a group, by name; nil without a claim
// that could grant.
func (s *Store) groupHomes(ctx context.Context, all []Channel, who Who) (map[string][]string, error) {
	if !s.claims(who) {
		return nil, nil
	}
	recs, err := s.listHomeGroups(ctx)
	if err != nil {
		return nil, err
	}
	out := map[string][]string{}
	for _, c := range all {
		for _, p := range recs[c.Name].Counting(c, s.allowed) {
			if homegroups.Has(who.Claim, p) {
				out[c.Name] = append(out[c.Name], p)
			}
		}
	}
	return out, nil
}

// GroupHomes are, by home, the groups through which the claim of who belongs to a home now: what
// the person's own list of homes shows (GET /v1/homes).
func (s *Store) GroupHomes(ctx context.Context, all []Channel, who Who) (map[string][]string, error) {
	return s.groupHomes(ctx, all, who)
}

// GroupAnchors are the anchors of a group's people (GroupReader), each once, in the order read; a
// `sub` the directory holds no identity for is left out. A failed read is an error.
func (s *Store) GroupAnchors(ctx context.Context, path string) ([]string, error) {
	if s.people == nil {
		return nil, errors.New("no realm read right (CB_AUTH_REALM_CLIENT_ID)")
	}
	subs, err := s.people.GroupMembers(ctx, path)
	if err != nil {
		return nil, err
	}
	var out []string
	for _, sub := range subs {
		a, err := s.anchorOf(ctx, sub)
		if err != nil {
			return nil, err
		}
		if a != "" && !slices.Contains(out, a) {
			out = append(out, a)
		}
	}
	return out, nil
}

// anchorOf is the anchor of `sub`, "" for none or a `sub` that is no key.
func (s *Store) anchorOf(ctx context.Context, sub string) (string, error) {
	if checkKey(sub) != nil {
		return "", nil
	}
	id, _, ok, err := s.Identity(ctx, sub)
	if err != nil || !ok {
		return "", err
	}
	return id.Anchor, nil
}

// groupPeople adds, to the bridge's answer m for c, the anchors of the people its groups give
// (ADR-043 point 7). A group past homegroups.MaxGroupMembers drops out alone and is named in
// m.TooLarge (#1432). Fail closed for every other failure: a read that fails adds no group's people
// and leaves the direct members as they are, and says so (GroupsUnread); so does a home whose
// groups count without a realm read right.
func (s *Store) groupPeople(ctx context.Context, c Channel, m *HomeMembers) {
	if !s.allowed.On() || !c.GroupsOpen() {
		return
	}
	gctx, cancel := context.WithTimeout(ctx, GroupReadTimeout)
	defer cancel()
	got := s.groupAnchorsOf(gctx, c)
	if m.TooLarge = got.tooLarge; len(m.TooLarge) > 0 {
		slog.Warn("directory: a home's groups past their bound add nobody (too_large)", "channel", c.Name,
			"groups", m.TooLarge, "bound", homegroups.MaxGroupMembers)
	}
	if got.err != nil {
		slog.Warn("directory: a home's group people unread", "channel", c.Name, "reason", got.err.Error())
		m.GroupsUnread = true
		return
	}
	for _, a := range got.anchors {
		if !slices.Contains(m.Members, a) {
			m.Members = append(m.Members, a)
		}
	}
}

// peopleRead is a read of the people of a home's counting groups: their anchors, the paths past
// their bound (sorted), and the first other error.
type peopleRead struct {
	anchors  []string
	tooLarge []string
	err      error
}

// add takes one group's read: a group too large is named, any other error kept once.
func (r *peopleRead) add(path string, got []string, err error) {
	switch {
	case errors.Is(err, homegroups.ErrGroupTooLarge):
		r.tooLarge = append(r.tooLarge, path)
	case err != nil:
		r.err = cmp.Or(r.err, err)
	default:
		r.anchors = append(r.anchors, got...)
	}
}

// groupAnchorsOf are the anchors of the people of the home's groups that count now; none without
// a record or a counting group.
func (s *Store) groupAnchorsOf(ctx context.Context, c Channel) peopleRead {
	g, _, _, err := s.HomeGroups(ctx, c.Name)
	if err != nil {
		return peopleRead{err: err}
	}
	return s.anchorsOfGroups(ctx, g.Counting(c, s.allowed))
}

// anchorsOfGroups reads every path: a group too large is named, and the read goes on.
func (s *Store) anchorsOfGroups(ctx context.Context, paths []string) peopleRead {
	var r peopleRead
	for _, p := range paths {
		got, err := s.GroupAnchors(ctx, p)
		r.add(p, got, err)
	}
	slices.Sort(r.tooLarge)
	return r
}

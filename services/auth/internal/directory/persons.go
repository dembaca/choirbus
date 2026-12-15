package directory

import (
	"context"
	"log/slog"
	"slices"
	"time"
)

// Persons is what the callout reads for an operator's credential (RT-6.43,
// the addition of 2026-11-25 to ADR-015, points 4 and 5): the anchor the
// directory holds for a `sub`, written by an earlier login or the import,
// never made here, and the channels that person may see.
type Persons struct {
	Store *Store
	// Now is the clock the trust index is read with; nil is time.Now.
	Now func() time.Time
	// Log gets the keys of trust records that cannot be read; nil is
	// slog.Default().
	Log *slog.Logger
}

// Anchor is the anchor of the identity `sub`; false when the directory has
// none (no credential for that person). It writes nothing.
func (p Persons) Anchor(ctx context.Context, sub string) (string, bool, error) {
	id, _, ok, err := p.Store.Identity(ctx, sub)
	if err != nil || !ok || id.Anchor == "" {
		return "", false, err
	}
	return id.Anchor, true, nil
}

// Visible lists, sorted, the channels the identity `sub` may see (ADR-016
// point 4, RT-6.43 step 3): the public ones, those it is a member of, and the
// channels of the agents that are the person's or trust the person directly,
// by the trust index the login service writes at each agent's credential
// (TrustOpened): only unexpired records, never over several steps. A trust
// record that cannot be read opens nothing and is logged by its key; a read
// of the bucket that fails is an error, no partial list.
func (p Persons) Visible(ctx context.Context, sub string) ([]string, error) {
	if err := checkKey(sub); err != nil {
		return nil, err
	}
	out, err := p.Readable(ctx, sub)
	if err != nil {
		return nil, err
	}
	opened, err := p.trust(ctx, sub, p.Store.TrustOpened)
	if err != nil {
		return nil, err
	}
	opened, err = p.open(ctx, opened)
	if err != nil {
		return nil, err
	}
	out = append(out, opened...)
	slices.Sort(out)
	return slices.Compact(out), nil
}

// Readable lists, sorted, the channels whose goal records the identity `sub` may read
// (RT-6.46 step 4, the owner's rule on #326): the ones it is a member of, and the public
// ones by the directory's own `public` flag. Not the channels of agents that merely trust
// the person: a goal record carries a home's whole plan and work, and an agent's word on
// whom it obeys is no membership. Fails closed like Visible.
func (p Persons) Readable(ctx context.Context, sub string) ([]string, error) {
	if err := checkKey(sub); err != nil {
		return nil, err
	}
	all, err := p.Store.ListChannels(ctx)
	if err != nil {
		return nil, err
	}
	var out []string
	for _, c := range all {
		if checkChannel(c.Name) == nil && c.Halt == nil && c.Retired == nil && (c.Public || slices.Contains(c.Members, sub)) {
			out = append(out, c.Name)
		}
	}
	slices.Sort(out)
	return slices.Compact(out), nil
}

// Answerable lists, sorted, the homes where the identity `sub` may answer an
// ask from the console (RT-6.43, issue 285): the homes of the agents that are
// the person's or trust the person directly, by the trust index
// (Store.TrustHomes). No public channel, no membership, no guest channel:
// those the person may read, but no agent there asks them. Fails closed
// like Visible.
func (p Persons) Answerable(ctx context.Context, sub string) ([]string, error) {
	if err := checkKey(sub); err != nil {
		return nil, err
	}
	homes, err := p.trust(ctx, sub, p.Store.TrustHomes)
	if err != nil {
		return nil, err
	}
	return p.open(ctx, homes)
}

// TrustHomes lists, sorted, the homes where the identity `sub` may publish trust objects to
// the agent's host (ADR-024, RT-6.52): the homes of the agents that are the person's own, by
// the trust index (the owner's anchor the login service recorded itself, never the host's
// trust list). Halted and retired channels are not among them, and a membership of a home
// gives no right (inviting other persons is gone since 0.123.0). Only a coarse filter: the
// host checks every object by its own pin. Fails closed like Answerable.
func (p Persons) TrustHomes(ctx context.Context, sub string) ([]string, error) {
	if err := checkKey(sub); err != nil {
		return nil, err
	}
	id, _, ok, err := p.Store.Identity(ctx, sub)
	if err != nil || !ok || id.Anchor == "" {
		return nil, err
	}
	return p.ownedHomes(ctx, id.Anchor)
}

// ownedHomes are the homes of the unexpired agents whose owner is anchor, open ones only.
func (p Persons) ownedHomes(ctx context.Context, anchor string) ([]string, error) {
	now := time.Now()
	if p.Now != nil {
		now = p.Now()
	}
	agents, err := p.Store.AgentsOf(ctx, anchor, now)
	if err != nil {
		return nil, err
	}
	var homes []string
	for _, a := range agents {
		if a.Home != "" && checkChannel(a.Home) == nil {
			homes = append(homes, a.Home)
		}
	}
	slices.Sort(homes)
	return p.open(ctx, slices.Compact(homes))
}

// SphereAgentsMax bounds the agents of a member's sphere (ADR-035 point 2): each takes two filters
// of the member's presence consumer.
const SphereAgentsMax = 256

// SphereHomesMax bounds the homes of a member's sphere: each takes three filters of the presence
// consumer and one each of the goals and askcards consumers, so a member's presence consumer holds
// at most 1 + 2*256 + 3*64 filters.
const SphereHomesMax = 64

// Sphere is what a member's reader may read (ADR-035 point 2), read by the login service at each
// issue from the directory and the trust index, never from a request.
type Sphere struct {
	// Homes: the open homes the person owns or is a member of, sorted, at most SphereHomesMax.
	// Not the homes of their own agents as such: an agent's home needs only to be public or to
	// have its owner as a member (Memberships), so one they do not belong to is a public channel,
	// which ADR-035 leaves out.
	Homes []string
	// Agents: the person's own agents, then the other agents whose attested home is one of Homes,
	// each by name and its owner's anchor; at most SphereAgentsMax, the newest credentials first.
	Agents []SphereAgent
	// Cut says that homes or agents were left out at a bound.
	Cut bool
}

// SphereAgent is one agent of a member's sphere: its NATS name and its owner's anchor, both as the
// trust index holds them (the login service's own record of the credential it issued).
type SphereAgent struct {
	Name  string
	Owner string
}

// Sphere reads the member's sphere of the identity `sub` (ADR-035 point 2): the homes they own or
// belong to, never a public channel they do not belong to, a guest channel or the home of an agent
// that only trusts them; halted and retired homes are not in it. Their own agents are in it
// wherever their homes are, by their presence alone. Without an anchor in the directory it has no
// agents, which the callout's path never meets: it writes the anchor (enrolPerson) before it reads
// the sphere. Fails closed: a read that fails is an error, no partial sphere.
func (p Persons) Sphere(ctx context.Context, sub string) (Sphere, error) {
	if err := checkKey(sub); err != nil {
		return Sphere{}, err
	}
	all, err := p.Store.ListChannels(ctx)
	if err != nil {
		return Sphere{}, err
	}
	var sp Sphere
	for _, c := range all {
		if checkChannel(c.Name) == nil && c.Halt == nil && c.Retired == nil && (c.Owner == sub || slices.Contains(c.Members, sub)) {
			sp.Homes = append(sp.Homes, c.Name)
		}
	}
	slices.Sort(sp.Homes)
	sp.Homes = slices.Compact(sp.Homes)
	if len(sp.Homes) > SphereHomesMax {
		sp.Homes, sp.Cut = sp.Homes[:SphereHomesMax], true
	}
	id, _, ok, err := p.Store.Identity(ctx, sub)
	if err != nil {
		return Sphere{}, err
	}
	if !ok || id.Anchor == "" {
		return sp, nil
	}
	agents, cut, err := p.sphereAgents(ctx, id.Anchor, sp.Homes)
	if err != nil {
		return Sphere{}, err
	}
	sp.Agents, sp.Cut = agents, sp.Cut || cut
	return sp, nil
}

// sphereAgents: the person's own agents first, then the others of homes, each name once, at most
// SphereAgentsMax.
func (p Persons) sphereAgents(ctx context.Context, anchor string, homes []string) ([]SphereAgent, bool, error) {
	now := time.Now()
	if p.Now != nil {
		now = p.Now()
	}
	own, err := p.Store.AgentsOf(ctx, anchor, now)
	if err != nil {
		return nil, false, err
	}
	in, err := p.Store.AgentsIn(ctx, homes, now)
	if err != nil {
		return nil, false, err
	}
	var out []SphereAgent
	seen := map[string]bool{}
	for _, r := range slices.Concat(own, in) {
		if seen[r.Agent] {
			continue
		}
		if len(out) == SphereAgentsMax {
			return out, true, nil
		}
		seen[r.Agent] = true
		out = append(out, SphereAgent{Name: r.Agent, Owner: r.Owner})
	}
	return out, false, nil
}

// open drops, from names the trust index gave, the channels that are halted
// or retired (ADR-023 point 5, RT-6.50 step 8); a channel the directory has no
// record of stays, as before the import. A read that fails is an error.
func (p Persons) open(ctx context.Context, names []string) ([]string, error) {
	var out []string
	for _, name := range names {
		if checkChannel(name) != nil {
			out = append(out, name)
			continue
		}
		c, _, ok, err := p.Store.Channel(ctx, name)
		if err != nil {
			return nil, err
		}
		if !ok || (c.Halt == nil && c.Retired == nil) {
			out = append(out, name)
		}
	}
	return out, nil
}

// trust reads one view of the trust index for the anchor of `sub`; none
// without an anchor. Unreadable records are logged by their keys only.
func (p Persons) trust(ctx context.Context, sub string, read func(context.Context, string, time.Time) ([]string, []string, error)) ([]string, error) {
	id, _, ok, err := p.Store.Identity(ctx, sub)
	if err != nil || !ok || id.Anchor == "" {
		return nil, err
	}
	now := time.Now()
	if p.Now != nil {
		now = p.Now()
	}
	got, unreadable, err := read(ctx, id.Anchor, now)
	if err != nil {
		return nil, err
	}
	if len(unreadable) > 0 {
		log := p.Log
		if log == nil {
			log = slog.Default()
		}
		// The keys only, never a value: they open nothing.
		log.Warn("trust records that cannot be read open nothing", "keys", unreadable)
	}
	return got, nil
}

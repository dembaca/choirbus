package directory

import (
	"cmp"
	"context"
	"log/slog"
	"slices"
	"strings"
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
	return p.VisibleOf(ctx, Who{Sub: sub})
}

// VisibleOf is Visible for who as the token presents them: the homes its group claim gives count
// as memberships (ADR-043 point 5, RT-6.61).
func (p Persons) VisibleOf(ctx context.Context, who Who) ([]string, error) {
	sub := who.Sub
	if err := checkKey(sub); err != nil {
		return nil, err
	}
	out, err := p.ReadableOf(ctx, who)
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
	return p.ReadableOf(ctx, Who{Sub: sub})
}

// ReadableOf is Readable for who as the token presents them: a home its group claim gives is a
// membership (ADR-043 point 5, RT-6.61).
func (p Persons) ReadableOf(ctx context.Context, who Who) ([]string, error) {
	return p.homesOf(ctx, who, func(c Channel) bool { return c.Public || slices.Contains(c.Members, who.Sub) })
}

// homesOf lists, sorted, the open homes that in says who belongs to, or that one of the token's
// groups gives (ADR-043 point 5). A read that fails is an error, no partial list.
func (p Persons) homesOf(ctx context.Context, who Who, in func(Channel) bool) ([]string, error) {
	if err := checkKey(who.Sub); err != nil {
		return nil, err
	}
	all, err := p.Store.ListChannels(ctx)
	if err != nil {
		return nil, err
	}
	via, err := p.Store.groupHomes(ctx, all, who)
	if err != nil {
		return nil, err
	}
	var out []string
	for _, c := range all {
		if openHome(c) && (in(c) || via[c.Name] != nil) {
			out = append(out, c.Name)
		}
	}
	slices.Sort(out)
	return slices.Compact(out), nil
}

// Answerable lists, sorted, the homes where the identity `sub` may answer an
// ask from the console (RT-6.43, issue 285): the homes of the agents that are
// the person's or trust the person directly, by the trust index
// (Store.AnswerHomes): also an agent whose last credential ended less than
// AnswerGrace ago, whose ask card still stands (#1547). No public channel, no
// membership, no guest channel: those the person may read, but no agent there
// asks them. Fails closed like Visible.
func (p Persons) Answerable(ctx context.Context, sub string) ([]string, error) {
	if err := checkKey(sub); err != nil {
		return nil, err
	}
	homes, err := p.trust(ctx, sub, p.Store.AnswerHomes)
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

// WishTarget is one agent a person may wish a steering role for (RT-6.70 step 2): one of the
// person's own running agents, Agent, in Home, a home the person owns.
type WishTarget struct {
	Home  string
	Agent string
}

// WishTargetsMax bounds a person's wish targets (RT-6.70 step 2): each takes two subjects of the
// credential, so a login never fails because of the number of agents. The agents with the newest
// credentials are kept; the others get no wish right until a newer one is cut instead.
const WishTargetsMax = 256

// WishTargets lists, sorted by home and agent, the person's own running agents whose attested home
// is an open home the identity `sub` owns (the channel record's owner, as the owned homes of
// /v1/homes; halted and retired homes are not among them): the agents the person's console login
// may publish a role wish for (RT-6.70 step 2, ADR-026's amendment of 2026-12-30). An agent of
// another person in the owned home is not in it, nor an own agent whose home is another person's.
// At most WishTargetsMax, those with the newest credentials (the trust index's issue time); cut
// counts the ones left out. Both from the directory and the trust index the login service writes
// itself, never from a request. Without an anchor it is empty. Fails closed: a read that fails is
// an error, no partial list.
func (p Persons) WishTargets(ctx context.Context, sub string) (targets []WishTarget, cut int, err error) {
	if err := checkKey(sub); err != nil {
		return nil, 0, err
	}
	id, _, ok, err := p.Store.Identity(ctx, sub)
	if err != nil || !ok || id.Anchor == "" {
		return nil, 0, err
	}
	all, err := p.Store.ListChannels(ctx)
	if err != nil {
		return nil, 0, err
	}
	owned := map[string]bool{}
	for _, c := range all {
		if c.Owner == sub && openHome(c) {
			owned[c.Name] = true
		}
	}
	if len(owned) == 0 {
		return nil, 0, nil
	}
	now := time.Now()
	if p.Now != nil {
		now = p.Now()
	}
	agents, err := p.Store.AgentsOf(ctx, id.Anchor, now)
	if err != nil {
		return nil, 0, err
	}
	targets, cut = newestWishTargets(agents, owned, WishTargetsMax)
	slices.SortFunc(targets, func(a, b WishTarget) int {
		return cmp.Or(strings.Compare(a.Home, b.Home), strings.Compare(a.Agent, b.Agent))
	})
	return targets, cut, nil
}

// newestWishTargets takes from agents, newest credential first as AgentsOf gives them, the targets
// whose home is owned, each once, at most room; cut counts the distinct ones left out.
func newestWishTargets(agents []AgentTrust, owned map[string]bool, room int) (out []WishTarget, cut int) {
	seen := map[WishTarget]bool{}
	for _, a := range agents {
		t := WishTarget{Home: a.Home, Agent: a.Agent}
		if !owned[a.Home] || seen[t] {
			continue
		}
		seen[t] = true
		if len(out) < room {
			out = append(out, t)
		} else {
			cut++
		}
	}
	return out, cut
}

// SphereAgentsMax bounds the agents of a member's sphere (ADR-035 point 2): each takes two filters
// of the member's presence consumer.
const SphereAgentsMax = 256

// SphereHomesMax bounds the homes of a member's sphere: each takes six filters of the presence
// consumer (crown claims, memberships, ask records, ask hints, role wishes and the role record,
// RT-6.70) and one each of the goals and askcards consumers, so a member's presence consumer holds
// at most 1 + 2*256 + 6*64 filters.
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
	// Ended: the agents of the same kinds whose last credential ended less than AnswerGrace ago
	// (#1547), for their last presence and attestation; after all of Agents, in the room
	// SphereAgentsMax leaves, never in place of a running agent. They are not running agents.
	Ended []SphereAgent
	// Cut says that homes or running agents were left out at a bound; ended agents never set it.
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
	return p.SphereOf(ctx, Who{Sub: sub})
}

// SphereOf is Sphere for who as the token presents them: a home its group claim gives is in the
// sphere as a membership is, and nothing more (ADR-043 points 1 and 8, RT-6.61): no trust, no
// answer right of its own.
func (p Persons) SphereOf(ctx context.Context, who Who) (Sphere, error) {
	sub := who.Sub
	homes, err := p.homesOf(ctx, who, func(c Channel) bool { return c.Owner == sub || slices.Contains(c.Members, sub) })
	if err != nil {
		return Sphere{}, err
	}
	sp := Sphere{Homes: homes}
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
	agents, ended, cut, err := p.sphereAgents(ctx, id.Anchor, sp.Homes)
	if err != nil {
		return Sphere{}, err
	}
	sp.Agents, sp.Ended, sp.Cut = agents, ended, sp.Cut || cut
	return sp, nil
}

// sphereAgents: the person's own running agents first, then the others of homes, each name once, at
// most SphereAgentsMax; then the ended ones of both (#1547) in the room left, never cut.
func (p Persons) sphereAgents(ctx context.Context, anchor string, homes []string) (running, ended []SphereAgent, cut bool, err error) {
	now := time.Now()
	if p.Now != nil {
		now = p.Now()
	}
	own, err := p.Store.AgentsOf(ctx, anchor, now)
	if err != nil {
		return nil, nil, false, err
	}
	in, err := p.Store.AgentsIn(ctx, homes, now)
	if err != nil {
		return nil, nil, false, err
	}
	gone, err := p.Store.EndedAgents(ctx, anchor, homes, now)
	if err != nil {
		return nil, nil, false, err
	}
	seen := map[string]bool{}
	running, cut = takeAgents(slices.Concat(own, in), seen, SphereAgentsMax)
	ended, _ = takeAgents(gone, seen, SphereAgentsMax-len(running))
	return running, ended, cut, nil
}

// takeAgents takes from recs, in their order, the agents not seen yet, at most room; true when one
// was left out at that bound.
func takeAgents(recs []AgentTrust, seen map[string]bool, room int) ([]SphereAgent, bool) {
	var out []SphereAgent
	for _, r := range recs {
		if seen[r.Agent] {
			continue
		}
		if len(out) >= room {
			return out, true
		}
		seen[r.Agent] = true
		out = append(out, SphereAgent{Name: r.Agent, Owner: r.Owner})
	}
	return out, false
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

// openHome: a well-formed channel that is neither halted nor retired.
func openHome(c Channel) bool {
	return checkChannel(c.Name) == nil && c.Halt == nil && c.Retired == nil
}

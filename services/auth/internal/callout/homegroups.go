package callout

// A home's Keycloak groups at each credential (ADR-043 point 5, RT-6.61): an agent's channels,
// a member's sphere and an operator's channels are granted from the group claim of the token
// presented at that issue, never from stored state. A group member is a member and nothing more:
// no attestation, no trust and no answer right of their own (ADR-043 point 8). The trust right
// below (GroupTrustHomes) is no trust either: it lets them leave their own signed settings for
// their own agents, and no other person's agent trusts them by it.

import (
	"context"
	"slices"
	"sync"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// GroupChannels is an IdentityChannels that also takes the token's group claim
// (directory.Channels). The service uses it when the Channels it was given offers it.
type GroupChannels interface {
	MembershipsOf(ctx context.Context, who directory.Who, channels []string) (map[string]bool, error)
}

// GroupSphere is a PersonSphere that also takes the token's group claim (directory.Persons).
type GroupSphere interface {
	SphereOf(ctx context.Context, who directory.Who) (directory.Sphere, error)
}

// GroupPersons is a Persons whose channel lists also take the token's group claim
// (directory.Persons).
type GroupPersons interface {
	VisibleOf(ctx context.Context, who directory.Who) ([]string, error)
	ReadableOf(ctx context.Context, who directory.Who) ([]string, error)
}

// GroupTrustHomes is a PersonTrustHomes that also gives the open homes the person owns or belongs
// to, with the token's group claim (directory.Persons, RT-6.52 step 10a from 0.134.0): the homes
// of their own agents first; cut says that the directory left some out at its bound.
type GroupTrustHomes interface {
	TrustHomesOf(ctx context.Context, who directory.Who) (homes []string, cut bool, err error)
}

// SetHomeGroups sets the operator's allowed home groups (CB_AUTH_HOME_GROUPS_FILE,
// CB_AUTH_HOME_GROUP_PARENT); nil: none. Before Serve.
func (s *Service) SetHomeGroups(a *homegroups.Allowed) { s.groups = a }

// whoOf is the identity as its token presents it: its `sub` and its group claim.
func whoOf(id token.Identity) directory.Who {
	return directory.Who{Sub: id.Subject, Claim: id.Groups}
}

// memberships asks of which channels the identity is a member, with the token's group claim where
// the Channels takes it.
func (s *Service) memberships(ctx context.Context, id token.Identity, ask []string) (map[string]bool, error) {
	if gc, ok := s.channels.(GroupChannels); ok {
		return gc.MembershipsOf(ctx, whoOf(id), ask)
	}
	if ic, ok := s.channels.(IdentityChannels); ok {
		return ic.MembershipsFor(ctx, id.Owner, id.Subject, ask)
	}
	return s.channels.Memberships(ctx, id.Owner, ask)
}

// sphereOf reads the sphere with the claim where sd takes it.
func sphereOf(ctx context.Context, sd PersonSphere, who directory.Who) (directory.Sphere, error) {
	if gs, ok := sd.(GroupSphere); ok {
		return gs.SphereOf(ctx, who)
	}
	return sd.Sphere(ctx, who.Sub)
}

// trustHomesOf reads the homes of a person's trust right (RT-6.52 step 10a): with the homes they
// own or belong to and the claim where th takes it, else the homes of their own agents alone.
func trustHomesOf(ctx context.Context, th PersonTrustHomes, who directory.Who) (homes []string, cut bool, err error) {
	if gt, ok := th.(GroupTrustHomes); ok {
		return gt.TrustHomesOf(ctx, who)
	}
	homes, err = th.TrustHomes(ctx, who.Sub)
	return homes, false, err
}

// TrustHomes are the homes a credential of who names for the trust right (trustRightOf), as far as
// the directory says: trustHomesOf's list without a name that is no subject token. The one place
// the rule stands, for the credential and for the list the admin API hands out in
// `GET /v1/my-agents` (`trust_homes`, RT-6.50 step 4). The list is no right: a credential carries
// the right only from a fresh login and with the TRUST stream on. It reads only; two calls give
// the same.
func TrustHomes(ctx context.Context, th PersonTrustHomes, who directory.Who) (homes []string, cut bool, err error) {
	homes, cut, err = trustHomesOf(ctx, th, who)
	if err != nil {
		return nil, false, err
	}
	return slices.DeleteFunc(slices.Clone(homes), func(h string) bool { return checkToken(h) != nil }), cut, nil
}

// SphereOf lets memberScope reach the directory's SphereOf through memberDir.
func (m memberDir) SphereOf(ctx context.Context, who directory.Who) (directory.Sphere, error) {
	return sphereOf(ctx, m.PersonSphere, who)
}

// visibleOf and readableOf read an operator's channels with the claim where dir takes it.
func visibleOf(ctx context.Context, dir Persons, who directory.Who) ([]string, error) {
	if gp, ok := dir.(GroupPersons); ok {
		return gp.VisibleOf(ctx, who)
	}
	return dir.Visible(ctx, who.Sub)
}

func readableOf(ctx context.Context, dir Persons, who directory.Who) ([]string, error) {
	if gp, ok := dir.(GroupPersons); ok {
		return gp.ReadableOf(ctx, who)
	}
	return dir.Readable(ctx, who.Sub)
}

// hintShortNames warns, while home groups are allowed, about a token whose group claim holds
// entries but no full path (ADR-043 point 2): no home's group can count for it. Once an hour per
// identity; an empty claim is not the mapper's doing and warns nothing.
func (s *Service) hintShortNames(id token.Identity) {
	if !s.groups.On() || !s.hints.ShortOnly(id.Subject, id.Groups, s.now()) {
		return
	}
	s.log.Warn("auth callout", "event", "group claim without full paths", "sub", id.Subject,
		"reason", "home groups are allowed, but no entry of the token's group claim starts with \"/\": "+
			"turn on \"Full group path\" in the client's group membership mapper, or no home's group counts")
}

// noteClaim remembers a member login's claim for the refresh while home groups are allowed.
func (s *Service) noteClaim(login string, id token.Identity, until int64) {
	if s.groups.On() {
		s.members.claims.note(login, claimed{sub: id.Subject, claim: id.Groups, until: until})
	}
}

// claimMax bounds the member logins whose claim this replica remembers for the member refresh.
const claimMax = 20000

// claims are the group claims of the member logins issued on this replica, until each
// credential's end: the member refresh (memberrefresh.go) reads a sphere anew without a token, and
// takes the claim the live credential was issued on, never a newer or a stored one.
type claims struct {
	mu sync.Mutex
	by map[string]claimed
}

// claimed is a credential's claim, with the `sub` it was issued to and its end.
type claimed struct {
	sub   string
	claim []string
	until int64
}

// note remembers the claim of a login's credential until its end.
func (c *claims) note(login string, got claimed) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.by == nil || len(c.by) >= claimMax {
		c.by = map[string]claimed{}
	}
	c.by[login] = got
}

// of is the claim of the login's live credential issued to sub; false when this replica issued none
// that lives, or issued it to another `sub` under the same login key.
func (c *claims) of(login, sub string, now time.Time) ([]string, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	got, ok := c.by[login]
	if !ok || !got.liveFor(sub, now) {
		return nil, false
	}
	return got.claim, true
}

// liveFor says whether the credential was issued to sub and still lives.
func (c claimed) liveFor(sub string, now time.Time) bool {
	return c.sub == sub && c.until > now.Unix()
}

package callout

// A new agent shows for a member at once (#1329, ADR-035 point 3). A member's presence consumer
// holds one exact filter per agent of the sphere and is made anew only at the console's renewal,
// up to 10 minutes after the agent's first login. So when an agent is indexed that is new, or with
// other homes than this replica last saw, the members who are logged in get their consumers made
// anew on a fresh sphere, after the agent's answer and on their own, so the agent's login is
// neither slower nor refused for it. Many logins at once make one pass.

import (
	"context"
	"errors"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
)

const (
	// memberRefreshWait collects the logins that come within it into one pass.
	memberRefreshWait = 2 * time.Second
	// memberRefreshGap is the least time between two passes, so no member's consumer is made
	// anew more than once in it.
	memberRefreshGap = 10 * time.Second
	// memberRefreshTimeout bounds one pass, memberRefreshEach one member's part of it: a directory
	// that hangs holds that member's person lock for no longer, so their own login is not kept
	// waiting for the whole pass.
	memberRefreshTimeout = 30 * time.Second
	// memberSeenMax bounds what this replica remembers of the agents it indexed.
	memberSeenMax = 20000
)

// memberRefreshEach is one member's part of a pass, a variable for the tests.
var memberRefreshEach = 5 * time.Second

// MemberRefresher is the consumers' part of the pass (consumers.Manager). A Consumers without it
// leaves the members to their renewal.
type MemberRefresher interface {
	MemberLogins(ctx context.Context) ([]consumers.MemberLogin, error)
	RefreshMember(ctx context.Context, person, login string, read func(context.Context) (consumers.MemberSphere, error)) (bool, error)
}

// seenAgent is an agent as last indexed on this replica: its owner, home and channels, and when its
// record ran out. One that came back after that is new for the members again: their next renewal
// took its filters out (a continued session).
type seenAgent struct {
	key string
	exp int64
}

type memberSync struct {
	mu      sync.Mutex
	seen    map[string]seenAgent // agent -> what was last indexed here
	pending bool
	running bool
	wait    time.Duration // 0: memberRefreshWait; tests shorten both
	gap     time.Duration
	claims  claims // the member logins' group claims, while home groups are allowed (RT-6.61)
}

// known says whether the agent was indexed here with this owner, home and channels and its record
// has not run out since; the caller holds the lock.
func (ms *memberSync) known(agent, key string, now int64) bool {
	old, ok := ms.seen[agent]
	if !ok || old.key != key {
		return false
	}
	return old.exp > now
}

// agentIndexed notes an agent just written to the trust index and starts a pass when it is new
// here or its owner or homes changed, or when it comes back after its record ran out. A renewal of a known agent starts nothing; after a restart
// each agent's first renewal counts as new once, which one pass takes together.
func (s *Service) agentIndexed(r directory.AgentTrust) {
	if _, ok := s.consumerHook().(MemberRefresher); !ok {
		return
	}
	chs := slices.Clone(r.Channels)
	slices.Sort(chs)
	key := r.Owner + "\x00" + r.Home + "\x00" + strings.Join(chs, ",")
	ms := &s.members
	ms.mu.Lock()
	if ms.known(r.Agent, key, s.now().Unix()) {
		ms.mu.Unlock()
		return
	}
	if ms.seen == nil || len(ms.seen) >= memberSeenMax {
		ms.seen = map[string]seenAgent{}
	}
	ms.seen[r.Agent] = seenAgent{key: key, exp: r.Exp}
	ms.pending = true
	start := !ms.running
	ms.running = true
	ms.mu.Unlock()
	if start {
		go s.memberPasses()
	}
}

// memberPasses runs a pass after the wait, and another when a login came meanwhile, never closer
// than the gap; it ends when none is wanted.
func (s *Service) memberPasses() {
	ms := &s.members
	wait, gap := memberRefreshWait, memberRefreshGap
	if ms.wait > 0 {
		wait, gap = ms.wait, ms.gap
	}
	for {
		time.Sleep(wait)
		ms.mu.Lock()
		ms.pending = false
		ms.mu.Unlock()
		s.bg.add()
		s.refreshMembers()
		s.bg.done()
		time.Sleep(gap)
		ms.mu.Lock()
		if !ms.pending {
			ms.running = false
			ms.mu.Unlock()
			return
		}
		ms.mu.Unlock()
		wait = 0
	}
}

// errNoLiveClaim: home groups are allowed and this replica holds no live claim of the login.
var errNoLiveClaim = errors.New("home groups are allowed and this replica holds no live claim of the login: left to its renewal")

// refreshMember makes one login's consumer anew; it says whether it did, and only logs why not.
// The login's claim is read inside the person's lock (in read), so a login noted while the
// refresh waited for it is the one the sphere is read with.
func (s *Service) refreshMember(ctx context.Context, mr MemberRefresher, sd PersonSphere, ml consumers.MemberLogin) bool {
	ctx, cancel := context.WithTimeout(ctx, memberRefreshEach)
	defer cancel()
	read := func(ctx context.Context) (consumers.MemberSphere, error) {
		who, ok := s.refreshWho(ml)
		if !ok {
			return consumers.MemberSphere{}, errNoLiveClaim
		}
		sp, err := sphereOf(directory.WithTrustRead(ctx), sd, who) // one read of the trust index (#1547)
		return memberSphere(sp, ml.Anchor), err
	}
	ok, err := mr.RefreshMember(ctx, ml.Person, ml.Login, read)
	level := slog.LevelWarn
	if errors.Is(err, errNoLiveClaim) {
		level = slog.LevelDebug
	}
	if err != nil {
		s.log.Log(ctx, level, "auth callout", "event", "member refresh", "person", ml.Person, "reason", err.Error())
	}
	return ok
}

// refreshMembers makes the presence consumers of the logged-in members anew on their fresh
// spheres; a member's sphere that cannot be read, or a consumer that cannot be made, is that
// member's renewal's to do, and only logged.
func (s *Service) refreshMembers() {
	mr, _ := s.consumerHook().(MemberRefresher)
	sd, _ := s.personHooks().dir.(PersonSphere)
	if mr == nil || sd == nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), memberRefreshTimeout)
	defer cancel()
	logins, err := mr.MemberLogins(ctx)
	if err != nil {
		s.log.Warn("auth callout", "event", "member refresh", "reason", err.Error())
		return
	}
	made := 0
	for _, ml := range logins {
		if s.refreshMember(ctx, mr, sd, ml) {
			made++
		}
	}
	level := slog.LevelDebug
	if made > 0 {
		level = slog.LevelInfo
	}
	s.log.Log(ctx, level, "auth callout", "event", "member refresh", "logins", len(logins), "made anew", made)
}

// refreshWho is the member as the refresh reads their sphere: without home groups by the `sub`
// alone, as before; with them only with the claim of the live credential this replica issued
// (claims), since a sphere read without it would drop the homes of their groups, and one read
// with a stored claim would grant from stored state (ADR-043 point 5). false: leave it to the
// login's renewal.
func (s *Service) refreshWho(ml consumers.MemberLogin) (directory.Who, bool) {
	if !s.groups.On() {
		return directory.Who{Sub: ml.Sub}, true
	}
	claim, ok := s.members.claims.of(ml.Login, ml.Sub, s.now())
	return directory.Who{Sub: ml.Sub, Claim: claim}, ok
}

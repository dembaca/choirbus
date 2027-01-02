package presence

import (
	"context"
	"errors"
	"log/slog"
	"strings"
	"sync"
	"time"

	"github.com/dembaca/choirbus/services/bridge/internal/homes"
)

// MaxCandidates caps the candidates a crown record lists (RT-6.38 step 11). It
// equals core.MaxCrownCandidates (a test pins it) and the MCP server's
// attest.CROWN_MAX_CANDIDATES. A longer list is cut, never paged: a reader
// that would need what was cut names no holder (fails closed).
const MaxCandidates = 16

// CrownWindow is how young a holder's presence must be: the MCP server's
// PRESENCE_FRESH_SEC (RT-6.38 step 2).
const CrownWindow = 90 * time.Second

// ResolveRetry is how long a home whose channel id could not be resolved waits
// before CrownView asks again: a record read is unauthenticated, so a failing
// lookup must not cost a Mattermost call per request.
const ResolveRetry = 30 * time.Second

// ResolveTimeout bounds one channel id lookup. It runs off the request's
// context: a client that aborts its request must not leave a failure behind.
const ResolveTimeout = 5 * time.Second

// ErrClaimsUnread: the bridge cannot say who holds the crown yet (neither one
// nor none): the crown claims or the memberships were not read to their end
// since the start, or the snapshot has no server time.
var ErrClaimsUnread = errors.New("the crown claims are not read yet")

// ErrNATSDown: the bridge's NATS connection is not connected, so its view of
// the claims and the presences may be stale (neither one nor none).
var ErrNATSDown = errors.New("the bridge's NATS connection is down")

// ErrHomeUnresolved: a home's channel id could not be resolved, so whether the
// channel is that home is not known yet.
var ErrHomeUnresolved = errors.New("a home's channel id is not resolved yet")

// Candidate is one qualified claimant of a home's crown.
type Candidate struct {
	Name string // its NATS name
	// Owner is its owner anchor: the one its fresh attestation names (which must
	// equal its presence subject's).
	Owner string
	Since time.Time // its claim time (its latest claim)
}

// Crown is one home's crown as the bridge's view has it: the candidates in the
// RT-6.38 order, at most MaxCandidates, Truncated when more qualified. The
// bridge does not pick the holder: each session takes the first candidate with
// an owner (lease.holder_order, RT-6.53 step 5), the owner-less ones only where
// none has an owner. No candidate: nobody.
type Crown struct {
	Home       string // the home's channel name, lower case
	Candidates []Candidate
	Truncated  bool
}

// Holder is the first candidate's name, "" for none: the holder by the claims
// alone, before any owner rule.
func (c Crown) Holder() string {
	if len(c.Candidates) == 0 {
		return ""
	}
	return c.Candidates[0].Name
}

// CrownView is the crown candidates of each home the bridge bridges over NATS (RT-6.38
// step 2), for the signed crown record (RT-6.26): computed at each call from
// the claims, the presences and the memberships the bridge reads on NATS,
// never from Mattermost. Only the homes' channel ids come from ChannelID: the
// bridge resolves each once and keeps it; one lookup at a time per home, off
// the request's context, and a failed one is asked again only after
// ResolveRetry and logged once until it succeeds (RT-6.38 step 11).
type CrownView struct {
	Homes     *homes.Set
	Claims    *Claims
	Presence  *Snapshot
	ChannelID func(ctx context.Context, home string) (string, error)
	// Connected says whether the bridge's NATS connection is up. While it is
	// down, and while it is nil (no connection wired), every home's record is
	// not known (503): the view fails closed.
	Connected func() bool
	// Attest is the login service's attestations (RT-6.38 step 1, #400). While
	// it is nil or its first replay is not read, every home's record is not
	// known (503).
	Attest *Attestations
	Log    *slog.Logger // nil: slog.Default()
	// Clock is the local clock for ResolveRetry; nil is time.Now.
	Clock func() time.Time

	mu     sync.Mutex
	ids    map[string]string    // home -> its resolved channel id
	tried  map[string]time.Time // home -> when its lookup began (in flight) or last failed
	logged map[string]bool      // home -> its failure was logged since the last success
	// missing is, per home, the claimants passed over for want of a fresh
	// record, last logged: a log line only when that set changes.
	missing map[string]string
}

// noteMissing logs which claimants of home are passed over for want of a
// fresh record (RT-6.53 step 1), once per change of that set; names ""
// clears it.
func (v *CrownView) noteMissing(home, names string) {
	v.mu.Lock()
	if v.missing == nil {
		v.missing = map[string]string{}
	}
	same := v.missing[home] == names
	v.missing[home] = names
	v.mu.Unlock()
	if same || names == "" {
		return
	}
	log := v.Log
	if log == nil {
		log = slog.Default()
	}
	log.Warn("crown record: passed over for want of a fresh login record (RT-6.53)",
		"home", home, "claimants", names)
}

func (v *CrownView) now() time.Time {
	if v.Clock != nil {
		return v.Clock()
	}
	return time.Now()
}

// resolve is home's channel id, false while it is not known. The retry window
// is reserved before the call, so concurrent requests make one Mattermost call
// and one log line; they answer 503 meanwhile.
func (v *CrownView) resolve(ctx context.Context, home string) (string, bool) {
	v.mu.Lock()
	if id, ok := v.ids[home]; ok {
		v.mu.Unlock()
		return id, true
	}
	if at, ok := v.tried[home]; ok && v.now().Sub(at) < ResolveRetry {
		v.mu.Unlock()
		return "", false
	}
	if v.tried == nil {
		v.tried, v.ids, v.logged = map[string]time.Time{}, map[string]string{}, map[string]bool{}
	}
	v.tried[home] = v.now()
	v.mu.Unlock()

	lctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), ResolveTimeout)
	id, err := v.ChannelID(lctx, home)
	cancel()

	v.mu.Lock()
	if err == nil {
		v.ids[home] = id
		delete(v.tried, home)
		delete(v.logged, home)
		v.mu.Unlock()
		return id, true
	}
	// any error is a failure with its retry window: the lookup's context is
	// detached, so the caller's cancel never reaches it
	v.tried[home] = v.now()
	first := !v.logged[home]
	v.logged[home] = true
	v.mu.Unlock()
	if first {
		log := v.Log
		if log == nil {
			log = slog.Default()
		}
		log.Error("crown records: the home's channel id cannot be resolved; its record answers 503 until it is",
			"home", home, "error", err)
	}
	return "", false
}

// usable keeps the qualified claimants q of home that stand by the home-wide
// rule (RT-6.53 step 1, as NatsPort.crown_view): a fresh login record whose
// owner is set, is the one its presence subject names and is the home's owner
// the record states for this home (ADR-030 part C: only the home owner's agents hold; no
// stated owner, nobody holds; a record of a later login for another home, same name, says
// nothing of this one). The others are left
// out and block nobody; those without a fresh record (not read yet, expired,
// an outage of the login service) are logged once per change. It runs over
// every qualified claimant, also those a cut list leaves out. owner maps each
// kept claimant to its owner anchor.
func (v *CrownView) usable(home string, q []Claimant) ([]Claimant, map[string]string) {
	kept, owner, unread := v.filter(home, q)
	v.noteMissing(home, strings.Join(unread, ", "))
	return kept, owner
}

// filter is usable without its log line: the kept claimants, their owners, and the names without
// a fresh record (CrownView.Holder asks too and must not repeat the warning).
func (v *CrownView) filter(home string, q []Claimant) (kept []Claimant, owner map[string]string, unread []string) {
	owner = map[string]string{}
	kept = q[:0:0]
	for _, k := range q {
		a, ok := v.Attest.Get(k.Name)
		if !ok {
			unread = append(unread, k.Name)
			continue
		}
		info, _ := v.Presence.Get(k.Name)
		if a.Owner == "" || a.Owner != OwnerAnchor(info.Owner) || a.Owner != a.HomeOwner ||
			!a.HasHome || a.Home != home {
			continue
		}
		owner[k.Name] = a.Owner
		kept = append(kept, k)
	}
	return kept, owner, unread
}

// Of is the crown of the home whose Mattermost channel id is channelID; ok
// false when it is no home of the bridge. ErrClaimsUnread before the claims,
// the memberships and the attestations were read; ErrNATSDown while the NATS
// connection is down or not wired; ErrHomeUnresolved when no home matches and
// a home's id is not resolved. A qualified claimant without a fresh login
// record, or whose record names no owner or another owner than its presence,
// is left out and blocks nobody (RT-6.53 step 1, ADR-030 point 1), as
// NatsPort.crown_view passes it over.
func (v *CrownView) Of(ctx context.Context, channelID string) (Crown, bool, error) {
	home, unresolved := v.homeOf(ctx, channelID)
	if home == "" {
		if unresolved {
			return Crown{}, false, ErrHomeUnresolved
		}
		return Crown{}, false, nil
	}
	if err := v.ready(); err != nil {
		return Crown{}, false, err
	}
	return v.crown(home), true, nil
}

// homeOf is the home whose channel id is channelID, "" when none is, and
// whether a home's id stayed unresolved along the way.
func (v *CrownView) homeOf(ctx context.Context, channelID string) (string, bool) {
	unresolved := false
	for _, home := range v.Homes.List() {
		id, ok := v.resolve(ctx, home)
		if !ok {
			unresolved = true
			continue
		}
		if id == channelID {
			return home, unresolved
		}
	}
	return "", unresolved
}

// ready says what the view still waits for before it can name a crown: the
// connection, then the claims, the memberships, the server time and the
// attestations.
func (v *CrownView) ready() error {
	if v.Connected == nil || !v.Connected() {
		return ErrNATSDown
	}
	if v.Claims == nil || !v.Claims.Read() || v.Presence == nil ||
		!v.Presence.MembersRead() || v.Presence.ServerNow().IsZero() ||
		v.Attest == nil || !v.Attest.Read() {
		return ErrClaimsUnread
	}
	return nil
}

// crown is home's record: the claimants the owner rule keeps, in the claims'
// order, at most MaxCandidates. It is the raw claim order, never the
// handover's taker: the record lists every candidate, and a reading session
// applies its own view to it (RT-6.38 step 12).
func (v *CrownView) crown(home string) Crown {
	q, owner := v.usable(home, v.Claims.Qualified(home, v.Presence, CrownWindow, v.Presence.CrownMember))
	c := Crown{Home: home}
	if len(q) > MaxCandidates {
		q, c.Truncated = q[:MaxCandidates], true
	}
	for _, k := range q {
		cand := Candidate{Name: k.Name, Since: k.At}
		cand.Owner = owner[k.Name]
		c.Candidates = append(c.Candidates, cand)
	}
	return c
}

// Holders names the holder of a home's crown: Claims by the claims alone, CrownView by the hosts'
// rule as well (RT-6.53 step 1).
type Holders interface {
	Holder(channel string, p PresenceOf, window time.Duration, member func(channel, name string) bool) string
	// Ready says what Holder reads was read to its end: before that it names nobody, which a caller
	// must not take for "nobody holds" (a refusal, a 👑 taken away).
	Ready() bool
}

// Ready says the claims and the login service's attestations were read (after a dropped
// connection both count again only from their next caught-up point).
func (v *CrownView) Ready() bool {
	return v.Claims != nil && v.Claims.Read() && v.Attest != nil && v.Attest.Read()
}

// Holder is the home's crown holder by the same rule the hosts and the crown record use (RT-6.53
// step 1, ADR-030 parts A and C): of the qualified claimants (as Claims.Holder counts them) those
// `usable` keeps, the taker of a handover that counts, else the first. A handover counts only
// while its releaser stood, as at the hosts (`_handover_of`: it is kept, or it left and its login
// record still makes it stand, `_left_releaser`). A first claimant without a usable login record,
// a foreign one, or one whose owner is not the home's, is passed over, so the 👑 shows on the real
// holder and its header line and goal writes are accepted. "" for none, and while the claims or
// the attestations are not read (Ready: fails closed, nothing is shown or written).
func (v *CrownView) Holder(channel string, p PresenceOf, window time.Duration,
	member func(channel, name string) bool) string {
	if !v.Ready() {
		return ""
	}
	q, _, _ := v.filter(channel, v.Claims.Qualified(channel, p, window, member))
	name, _ := v.Claims.pick(channel, q, v.releaserStood(channel))
	return name
}

// releaserStood says the releaser of channel's recorded handover stood when it released: its login
// record is usable, whether it still claims or left (its bye, a stale presence). True where no
// handover is recorded, since pick then has no handover to count.
func (v *CrownView) releaserStood(channel string) bool {
	from := v.Claims.releaser(channel)
	if from == "" {
		return true
	}
	kept, _, _ := v.filter(channel, []Claimant{{Name: from}})
	return len(kept) == 1
}

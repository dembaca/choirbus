package presence

import (
	"encoding/json"
	"errors"
	"maps"
	"math"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"
)

// ClaimKeep is how long a crown claim counts: the PRESENCE stream's max age
// (24 h), just over the 23 h after which a member claims again (RT-6.38).
const ClaimKeep = 24 * time.Hour

// nameRE is an agent's NATS name as a subject token, the bus's rule: the
// login service's (callout nameRE) and the MCP server's (natsbus.AGENT_RE).
// A narrower rule here would hide a holder whose name it refuses, and the
// crown would read as another agent's. The request scaffold
// (requests.agentRE) takes the same rule, so such a holder's requests are
// answered: its permission DMs go out under the bridge bot, but a name that is
// no Mattermost username never has a bot of its own, so its header line is
// refused for good (header.Writer.Possible).
//
// It must stay equal to the MCP server's natsbus.AGENT_RE and attest._NATS_NAME,
// which parse the crown record's candidate names (the fixture
// mcp/tests/testdata/bridge-crown.jws carries the widest name).
var nameRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`)

// channelRE is a channel's token on the bus, as the directory keeps it.
var channelRE = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,63}$`)

// reservedNames are the subject tokens no agent's name may equal, in any case
// (#274): the MCP server's natsbus.RESERVED_NAMES and the login service's
// callout reservedNames. A test on each side reads the other's list.
var reservedNames = []string{
	"account", "accounts", "anchor", "ask", "askhint", "askrefused", "askstate", "attest", "bot", "bridge", "bus", "ch",
	"console-metrics", "copied", "crown", "deliver", "directory", "dm", "hu",
	"identity", "import", "machine", "mattermost", "member", "metrics", "moved", "notice", "person",
	"planb", "presence", "req", "stats", "v1", "x",
}

// personNamePrefix is the login service's default person prefix, which the
// MCP server refuses always (natsbus.PERSON_NAME_PREFIX).
const personNamePrefix = "person-"

// agentOK is natsbus.agent_ok without configured prefixes: nameRE's form, no
// reserved name and not the person prefix first, in any case. A claim's to
// names a taker only by it, as the sessions read it (RT-6.38 step 12).
func agentOK(name string) bool {
	if !nameRE.MatchString(name) {
		return false
	}
	low := strings.ToLower(name)
	return !slices.Contains(reservedNames, low) && !strings.HasPrefix(low, personNamePrefix)
}

// ClaimSubject splits presence.crown.<channel>.<name>, a crown claim
// (RT-6.38 step 1).
func ClaimSubject(subject string) (channel, name string, ok bool) {
	parts := strings.Split(subject, ".")
	if len(parts) != 4 || parts[0] != "presence" || parts[1] != "crown" ||
		!channelRE.MatchString(parts[2]) || !nameRE.MatchString(parts[3]) {
		return "", "", false
	}
	return parts[2], parts[3], true
}

// HandoverKeep is how long a recorded handover counts: the MCP server's
// natsbus.HANDOVER_SEC (RT-6.38 step 12).
const HandoverKeep = 300 * time.Second

// TakePending is how long a claim marked take stays a pending take: the MCP
// server's natsbus.TAKE_PENDING_SEC (RT-6.38 step 12).
const TakePending = 900 * time.Second

// DefaultBeat is the hosts' crown beat when CB_CROWN_BEAT_SEC is not set
// (lease.crown_beat_sec).
const DefaultBeat = 60 * time.Second

// RenewSinceMax and RenewMinAge are the bounds of a renewal's place (RT-6.38
// step 1, #1416), natsbus's RENEW_SINCE_MAX_SEC and RENEW_MIN_AGE_SEC: a claim
// keeps its place by renewals for a week at most, and a renewal of a claim not
// in view names a since at least 22 h before it (an honest one is 23 h old).
const (
	RenewSinceMax = 7 * 24 * time.Hour
	RenewMinAge   = 22 * time.Hour
)

// Claim is what a claim's body says beside {"v":1} (RT-6.38 step 12): Take
// marks a pending take, To names the agent a holder's re-claim hands the
// crown to ("" none), Since is a renewal's place (step 1; zero for a plain
// claim). Withdrawn marks the claim's withdrawal (#1573): the JSON text
// "withdrawn" on the claim's subject, no object.
type Claim struct {
	Take      bool
	To        string
	Since     time.Time
	Withdrawn bool
}

// Withdrawal is the JSON text of a crown claim's withdrawal (RT-6.38 step 1,
// #1573), natsbus.WITHDRAWN: a JSON string, not an object.
const Withdrawal = "withdrawn"

// isWithdrawal is natsbus.is_withdrawal: the body is the JSON string
// "withdrawn". An empty body or any other text is none.
func isWithdrawal(body []byte) bool {
	var s string
	return len(body) > 0 && len(body) <= 64 && json.Unmarshal(body, &s) == nil && s == Withdrawal
}

// DecodeClaim reads a claim's body: a JSON object, as the MCP server reads it
// (natsbus.decode_claim). A take that is not true, or a to that is no agent's
// name (agentOK), reads as absent, never as an error: the claim still counts, or the
// claim order would differ from an older agent's. The JSON text "withdrawn"
// is a withdrawal (Claim.Withdrawn, #1573); an empty body stays an error, as
// the hosts read it (RT-6.42 step 10).
func DecodeClaim(body []byte) (Claim, error) {
	if isWithdrawal(body) {
		return Claim{Withdrawn: true}, nil
	}
	var obj map[string]any
	if err := json.Unmarshal(body, &obj); err != nil || obj == nil {
		return Claim{}, errors.New("a claim is no JSON object")
	}
	c := Claim{Take: obj["take"] == true}
	if to, ok := obj["to"].(string); ok && agentOK(to) {
		c.To = to
	}
	c.Since = claimSince(obj["since"])
	return c, nil
}

// claimSince is natsbus.decode_claim_since: a number in (0, 1e12) seconds,
// else none (the zero time).
func claimSince(v any) time.Time {
	since, ok := v.(float64)
	if !ok {
		return time.Time{}
	}
	if since <= 0 || since >= 1e12 {
		return time.Time{}
	}
	whole := math.Floor(since)
	return time.Unix(int64(whole), int64(math.Round((since-whole)*1e9)))
}

// renewalPlace is natsbus.renewal_place (RT-6.38 step 1, #1416): the place a
// renewal with since at the stream's time at keeps, kept being the place of the
// claim in view (inView); ok false makes it a plain claim. The place is kept,
// else since; it is plain when that place is more than RenewSinceMax before at
// or after it, or, with no claim in view, when since is younger than RenewMinAge.
func renewalPlace(since, at, kept time.Time, inView bool) (time.Time, bool) {
	if since.IsZero() {
		return time.Time{}, false
	}
	place := since
	if inView {
		place = kept
	}
	if at.Sub(place) > RenewSinceMax || place.After(at) {
		return time.Time{}, false
	}
	if !inView && at.Sub(since) < RenewMinAge {
		return time.Time{}, false
	}
	return place, true
}

type claim struct {
	seq uint64
	at  time.Time // the claim's place in the order: the stream's time of the claim, or the since a renewal kept
	// seen is the stream's time of its newest claim or renewal, what its age
	// counts from (natsbus's claim_seen, RT-6.38 step 1).
	seen time.Time
	Claim
}

// age is the claim's age at now, from its newest claim or renewal.
func (cl claim) age(now time.Time) time.Duration { return now.Sub(cl.seen) }

// handover is one recorded by Observed (RT-6.38 step 12): the holder that
// released, the agent it named, and the stream's time of its claim.
type handover struct {
	from, to string
	at       time.Time
	// taken: the taker claimed marked take after the handover; a plain claim of
	// it afterwards (its own release) spends the handover (#618, natsbus's
	// _spend_handover), so a take again within HandoverKeep does not count it twice.
	taken bool
}

// Claims keeps the newest crown claim per channel and name, as the bridge's
// own consumer replays them at every start (crown_consumer.go), and the
// server's time, which runs on from the newest one seen. The zero value is
// ready; it is safe for concurrent use.
type Claims struct {
	mu      sync.RWMutex
	by      map[string]map[string]claim // channel -> name -> claim
	staging map[string]map[string]claim // a new consumer's replay until it caught up
	// handovers is the latest handover recorded per channel; a replay keeps it.
	handovers map[string]handover
	// withdrawn is the latest withdrawal per channel and name (#1573), kept
	// ClaimKeep through replays, so a late claim from before it counts not again.
	withdrawn map[string]map[string]mark
	srvNow    time.Time
	seenAt    time.Time
	read      bool // a replay was read to its end
	// Clock is the local clock; nil is time.Now (tests set it).
	Clock func() time.Time
	// Presence and Member are the claim order's own rule (Qualified, with
	// CrownWindow) by which Observed tells whether a claim naming a taker comes
	// from the holder (RT-6.38 step 12, #597); without Presence no handover is
	// recorded, and the holder is the claim order's first.
	Presence PresenceOf
	Member   func(channel, name string) bool
	// MembersRead says the memberships Member reads were read to their end
	// (Snapshot.MembersRead); before that no handover is recorded, as every
	// claimant would read as no member. nil waits for nothing.
	MembersRead func() bool
	// PresencesRead says the presences Presence reads are complete
	// (Snapshot.PresencesRead); before that no handover is recorded, as a
	// holder whose presence has not arrived yet would leave the second in the
	// claim order first. nil waits for nothing.
	PresencesRead func() bool
	// Beat is the hosts' crown beat (CB_CROWN_BEAT_SEC); 0 is DefaultBeat.
	// A handover names its taker the holder for two beats (HolderClaim).
	Beat time.Duration
}

func (c *Claims) clock() time.Time {
	if c.Clock != nil {
		return c.Clock()
	}
	return time.Now()
}

// Begin starts a replay by a new consumer: its claims replace the old ones at
// Commit, so a claim gone from the stream leaves nothing behind.
func (c *Claims) Begin() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.staging = map[string]map[string]claim{}
}

// Commit ends the replay.
func (c *Claims) Commit() {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.staging != nil {
		c.by, c.staging = c.staging, nil
	}
	c.read = true
}

// Unread marks the claims as not read until the next Commit: the bridge's
// NATS connection dropped, so what they hold may be stale (RT-6.38 step 11).
// What they hold stays for the next Commit.
func (c *Claims) Unread() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.read = false
}

// Read says whether the claims were read once to the end: before that no
// holder is known, and no crown is shown or header line written.
func (c *Claims) Read() bool {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.read
}

// Seed sets the server's time from the server's own answer (the consumer's
// creation), so after a start an old claim reads as old.
func (c *Claims) Seed(at time.Time) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.see(at)
}

func (c *Claims) see(at time.Time) {
	if at.After(c.srvNow) {
		c.srvNow, c.seenAt = at, c.clock()
	}
}

// Observed takes a claim of name in channel with a body that says nothing
// beside {"v":1}: ObservedClaim with no take and no taker.
func (c *Claims) Observed(channel, name string, seq uint64, at time.Time) {
	c.ObservedClaim(channel, name, seq, at, Claim{})
}

// ObservedClaim takes a claim of name in channel, its stream sequence, time
// and body. A claim older than the one kept (by time, then sequence) changes
// nothing. A claim naming a taker records a handover (RT-6.38 step 12, #597),
// as natsbus does: only outside a replay (an earlier claim may be missing in
// one), only once the claims were read, only from the claimer that was first
// of the claim order (Qualified) just before this claim, and never to itself.
// A withdrawal drops the claim (withdraw); a claim from before a withdrawal
// counts for nothing (#1573).
func (c *Claims) ObservedClaim(channel, name string, seq uint64, at time.Time, body Claim) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.see(at)
	ch := c.claimsOf(channel)
	if body.Withdrawn {
		c.withdraw(ch, channel, name, mark{at, seq})
		return
	}
	if c.withdrawnBefore(channel, name, mark{at, seq}, body.Since) {
		return
	}
	if renew(ch, name, seq, at, body.Since) {
		return
	}
	old, ok := ch[name]
	if ok && (at.Before(old.at) || at.Equal(old.at) && seq <= old.seq) {
		return
	}
	first := c.first(ch, channel, body)
	ch[name] = claim{seq: seq, at: at, seen: later(at, old.seen), Claim: Claim{Take: body.Take, To: body.To}}
	if first == name && body.To != name {
		if c.handovers == nil {
			c.handovers = map[string]handover{}
		}
		c.handovers[channel] = handover{from: name, to: body.To, at: at}
		return
	}
	c.spend(channel, name, at, body.Take)
}

// claimsOf is channel's claims that ObservedClaim writes: the replay's during
// one, else the kept ones, made where missing. c.mu is held.
func (c *Claims) claimsOf(channel string) map[string]claim {
	m := c.by
	if c.staging != nil {
		m = c.staging
	}
	if m == nil {
		m = map[string]map[string]claim{}
		c.by = m
	}
	ch := m[channel]
	if ch == nil {
		ch = map[string]claim{}
		m[channel] = ch
	}
	return ch
}

// renew applies a renewal of name's claim in ch (RT-6.38 step 1), as
// natsbus.NatsBus._on_renewal: it keeps the place renewalPlace gives, the claim
// in view being one younger than ClaimKeep (older, the hosts have pruned it),
// carries no take and no taker, records no handover and spends none. False: a
// plain claim.
func renew(ch map[string]claim, name string, seq uint64, at, since time.Time) bool {
	old, inView := ch[name]
	inView = inView && old.age(at) < ClaimKeep
	place, ok := renewalPlace(since, at, old.at, inView)
	if !ok {
		return false
	}
	if inView {
		seq = old.seq
	}
	ch[name] = claim{seq: seq, at: place, seen: later(at, old.seen)}
	return true
}

// mark is a message's place in the stream: its time, then its sequence.
type mark struct {
	at  time.Time
	seq uint64
}

// after says m comes after o, by time, then sequence.
func (m mark) after(o mark) bool {
	return m.at.After(o.at) || m.at.Equal(o.at) && m.seq > o.seq
}

// withdraw applies name's withdrawal at w in channel's claims ch (RT-6.38
// step 1, #1573), as natsbus.NatsBus._on_withdrawal: the claim, its place and
// any handover it gave or took are dropped and w is kept ClaimKeep; a claim
// newer than w stays. c.mu is held.
func (c *Claims) withdraw(ch map[string]claim, channel, name string, w mark) {
	if old, ok := c.withdrawn[channel][name]; ok && !w.after(old) {
		return
	}
	if cl, ok := ch[name]; ok && !w.after(mark{later(cl.at, cl.seen), cl.seq}) {
		return
	}
	c.keepWithdrawal(channel, name, w)
	delete(ch, name)
	if h, ok := c.handovers[channel]; ok && (h.from == name || h.to == name) {
		delete(c.handovers, channel)
	}
}

// keepWithdrawal keeps name's withdrawal w in channel and forgets the
// channel's withdrawals older than ClaimKeep. c.mu is held.
func (c *Claims) keepWithdrawal(channel, name string, w mark) {
	if c.withdrawn == nil {
		c.withdrawn = map[string]map[string]mark{}
	}
	if c.withdrawn[channel] == nil {
		c.withdrawn[channel] = map[string]mark{}
	}
	maps.DeleteFunc(c.withdrawn[channel], func(_ string, o mark) bool { return c.now().Sub(o.at) >= ClaimKeep })
	c.withdrawn[channel][name] = w
}

// withdrawnBefore is natsbus.withdrawn_before: a claim at m renewing since
// (zero: a plain claim) counts for nothing when name's withdrawal in channel,
// younger than ClaimKeep, is not older than it, or is newer than since. c.mu
// is held.
func (c *Claims) withdrawnBefore(channel, name string, m mark, since time.Time) bool {
	w, ok := c.withdrawn[channel][name]
	if !ok || c.now().Sub(w.at) >= ClaimKeep {
		return false
	}
	return !m.after(w) || !since.IsZero() && !since.After(w.at)
}

func later(a, b time.Time) time.Time {
	if b.After(a) {
		return b
	}
	return a
}

// spend marks channel's handover taken by its taker's take after it, and drops
// it at that taker's plain claim after such a take (#618): a release of the
// taker, after which a take again must not jump the claim order a second time.
// A plain claim before its take (a renewal) changes nothing.
func (c *Claims) spend(channel, name string, at time.Time, take bool) {
	h, ok := c.handovers[channel]
	if !ok || h.to != name || !at.After(h.at) {
		return
	}
	switch {
	case take:
		h.taken = true
		c.handovers[channel] = h
	case h.taken:
		delete(c.handovers, channel)
	}
}

// first is the claimer that may record a handover by a claim with body in the
// channel's claims ch, before the claim is applied (ObservedClaim): the first
// of the claim order, "" for a claim naming no taker, during a replay, before
// the claims, the memberships or the presences were read or without the claim
// order's rule. c.mu is held.
func (c *Claims) first(ch map[string]claim, channel string, body Claim) string {
	if body.To == "" || c.staging != nil || !c.read || c.Presence == nil ||
		c.MembersRead != nil && !c.MembersRead() || c.PresencesRead != nil && !c.PresencesRead() {
		return ""
	}
	if q := qualified(ch, channel, c.Presence, CrownWindow, c.Member, c.now()); len(q) > 0 {
		return q[0].Name
	}
	return ""
}

// Now is the server's time: the newest seen, run on by the local clock since.
// Zero before anything was seen.
//
// It runs on, as Snapshot.ServerNow and the console's server_now do, because the bridge sends no
// presence of its own (a connected host's, every 30 s, moves its newest stamp on): with nothing
// more delivered, as when the only agent ended without a bye, its presence, its claim and the 👑
// would never go stale here (RT-6.38). Only the time elapsed comes from the local clock
// (monotonic), never the time of day.
func (c *Claims) Now() time.Time {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.now()
}

// now is Now with c.mu held.
func (c *Claims) now() time.Time {
	if c.srvNow.IsZero() {
		return time.Time{}
	}
	return c.srvNow.Add(c.clock().Sub(c.seenAt))
}

func (c *Claims) beat() time.Duration {
	if c.Beat > 0 {
		return c.Beat
	}
	return DefaultBeat
}

// Claimants are the names with a claim in channel younger than ClaimKeep (from
// its newest claim or renewal).
func (c *Claims) Claimants(channel string) []string {
	now := c.Now()
	c.mu.RLock()
	defer c.mu.RUnlock()
	var out []string
	for name, cl := range c.by[channel] {
		if cl.age(now) < ClaimKeep {
			out = append(out, name)
		}
	}
	slices.Sort(out)
	return out
}

// PresenceOf is what Holder reads of the presence snapshot.
type PresenceOf interface {
	Get(name string) (Info, bool)
}

// Holder is the crown of channel by the claims (RT-6.38 step 2): of the
// claimants whose presence is fresh by the server's time (younger than window,
// not offline, not bye) and, with member set, that are members of channel, the
// first by (claim time, stream sequence, name); "" for none, and before the
// claims were read. It is the MCP server's natsbus.crown_candidates, first
// entry, except while a handover names its taker (HolderClaim, #597). The MCP server's own view also passes over a claimant without
// a usable login record (lease.holder_order, RT-6.53 step 1), which Claims alone cannot see: the
// 👑 mirror, the header line and the goal record's writer take CrownView.Holder instead (Holders).
func (c *Claims) Holder(channel string, p PresenceOf, window time.Duration,
	member func(channel, name string) bool) string {
	name, _ := c.HolderClaim(channel, p, window, member)
	return name
}

// HolderClaim is Holder with the holder's claim time, the server's time of its
// latest claim (zero for none); not since when it holds the crown. While a
// handover counts and within its bound (taker) the holder is its taker, from
// the release on (RT-6.38 step 12, RT-6.6, #597), as the MCP server's
// nats_port._view_holder; otherwise the first of the claim order.
func (c *Claims) HolderClaim(channel string, p PresenceOf, window time.Duration,
	member func(channel, name string) bool) (string, time.Time) {
	return c.pick(channel, c.Qualified(channel, p, window, member), true)
}

// Ready says the claims were read to their end (Holders).
func (c *Claims) Ready() bool { return c != nil && c.Read() }

// releaser is who released the crown in channel's recorded handover, "" for none.
func (c *Claims) releaser(channel string) string {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.handovers[channel].from
}

// pick is the holder among the qualified claimants q of channel, in claim order: the taker of a
// handover that counts, else the first. q may be the qualified ones less those without a usable
// login record (CrownView.Holder); "" and the zero time for none. A handover counts only with
// `handover` set: CrownView.Holder clears it when the releaser did not stand, as the hosts do.
func (c *Claims) pick(channel string, q []Claimant, handover bool) (string, time.Time) {
	if len(q) == 0 {
		return "", time.Time{}
	}
	if !handover {
		return q[0].Name, q[0].At
	}
	if k, ok := c.taker(channel, q); ok {
		return k.Name, k.At
	}
	return q[0].Name, q[0].At
}

// taker is the taker of channel's recorded handover while it names the holder
// (RT-6.38 step 12, #597), as NatsPort._crown_handover with _handover_of reads
// it: the handover younger than HandoverKeep, its taker among the qualified q
// with a pending take (its latest claim marked take, younger than
// TakePending), and the server's time less than two crown beats past the later
// of the release claim and the taker's latest claim, so a late take still gets
// a full bound. The releaser counts within that bound whether it still
// qualifies or left after its release (its bye, a stale presence: release(to=)
// and then session_end is the normal way): the handover was recorded only
// while it was first of the claim order, so it stood when it released
// (_left_releaser); taker applies no record rule itself: Claims.Holder counts the claims alone, and CrownView.Holder asks whether the releaser stood (releaserStood) before it counts the handover, as the hosts do (lease.holder_order).
func (c *Claims) taker(channel string, q []Claimant) (Claimant, bool) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	now := c.now()
	h, ok := c.handovers[channel]
	if !ok || now.Sub(h.at) >= HandoverKeep {
		return Claimant{}, false
	}
	i := slices.IndexFunc(q, func(k Claimant) bool { return k.Name == h.to })
	if i < 0 {
		return Claimant{}, false
	}
	cl, claimed := c.by[channel][h.to]
	// #618: a taker with no claim since the release (its take has not landed)
	// holds as well, within two beats of the release (since stays h.at); a claim
	// at the release's very time counts as one since it, as the MCP server reads it.
	awaited := !claimed || cl.at.Before(h.at)
	if !awaited && (!cl.Take || now.Sub(cl.at) >= TakePending) {
		return Claimant{}, false
	}
	since := h.at
	if cl.at.After(since) {
		since = cl.at
	}
	if now.Sub(since) >= 2*c.beat() {
		return Claimant{}, false
	}
	return q[i], true
}

// Claimant is a crown claimant that qualifies: its NATS name and its claim
// time, its place in the order (the server's time of its latest claim, or the
// since a renewal kept, RT-6.38 step 1).
type Claimant struct {
	Name string
	At   time.Time
}

// Qualified is every claimant of channel that Holder considers, in its order:
// a claim younger than ClaimKeep (from its newest claim or renewal), a fresh presence (younger than window, not
// offline, not bye) and, with member set, a member of channel; ordered by
// (claim time, stream sequence, name). nil before the claims were read. The
// crown record signs this list less the claimants without a usable login record
// (CrownView.usable, RT-6.53 step 5); a reading session takes the home-wide holder
// from it (lease.holder_order), which looks past owner-less candidates.
func (c *Claims) Qualified(channel string, p PresenceOf, window time.Duration,
	member func(channel, name string) bool) []Claimant {
	if !c.Read() {
		return nil
	}
	c.mu.RLock()
	defer c.mu.RUnlock()
	return qualified(c.by[channel], channel, p, window, member, c.now())
}

// qualified is Qualified over one channel's claims at the server's time now.
func qualified(claims map[string]claim, channel string, p PresenceOf, window time.Duration,
	member func(channel, name string) bool, now time.Time) []Claimant {
	type cand struct {
		name string
		cl   claim
	}
	var cands []cand
	for name, cl := range claims {
		if cl.age(now) < ClaimKeep {
			cands = append(cands, cand{name, cl})
		}
	}
	slices.SortFunc(cands, func(a, b cand) int {
		if d := a.cl.at.Compare(b.cl.at); d != 0 {
			return d
		}
		switch {
		case a.cl.seq < b.cl.seq:
			return -1
		case a.cl.seq > b.cl.seq:
			return 1
		}
		return strings.Compare(a.name, b.name)
	})
	var out []Claimant
	for _, k := range cands {
		info, ok := p.Get(k.name)
		// As crown_candidates: a presence of window or older does not count.
		if !ok || info.At.IsZero() || now.Sub(info.At) >= window ||
			info.Status == Offline || info.Status == Bye {
			continue
		}
		if member != nil && !member(channel, k.name) {
			continue
		}
		out = append(out, Claimant{Name: k.name, At: k.cl.at})
	}
	return out
}

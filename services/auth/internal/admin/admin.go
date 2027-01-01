// Package admin is the directory's HTTP API (RT-6.40): channels, their
// members and the pending name claims.
// It speaks JSON only, wants a Keycloak access token on every request and
// never logs one. Nothing in the directory makes anyone an admin: the group
// claim of the token does.
package admin

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math"
	"net"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"golang.org/x/time/rate"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/passkeys"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// Verifier checks an access token (token.Verifier).
type Verifier interface {
	Verify(ctx context.Context, raw string) (token.Identity, error)
}

// PersonVerifier checks a token of the console's client (token.Verifier's
// VerifyRealm).
type PersonVerifier interface {
	VerifyRealm(ctx context.Context, raw string) (token.Identity, error)
}

// Persons asks the realm about people (ADR-023 point 5): Self proves the
// read right works at all, so that "gone" is never read from a broken check.
type Persons interface {
	Exists(ctx context.Context, sub string) (exists bool, err error)
	Self(ctx context.Context) error
}

// The brake's causes the admin API tells apart and the text it refuses with: the callout's
// (callout.ByAll, callout.ByUnreadable, callout.ErrStopped), which this package does not import,
// since the callout's tests import it; TestTheBrakesWordsAreTheCallouts holds them equal.
const (
	brakeByAll        = "all"
	brakeByUnreadable = "unreadable"
	brakeStopped      = "stopped by the emergency brake"
)

// Brake is the emergency brake as the admin API asks it (callout.Brake, RT-6.39 step 4): Keyed
// says whether it may hold anyone, Cause why it holds an identity (callout.ByUnreadable,
// callout.BySub, callout.ByAnchor, callout.ByAll or "").
type Brake interface {
	Keyed() bool
	Cause(sub, anchor string) string
}

// Config configures the handler.
type Config struct {
	AdminGroup string // the token group that makes an admin; required
	// Brake is the login service's emergency brake (RT-6.39 step 4); required: every route asks
	// it after the token and the rate limit per identity (unbraked).
	Brake Brake
	// MemberGroup is the token group of the bus's members (CB_AUTH_MEMBER_GROUP); required:
	// a console person outside it is outside the login rule (outsideRule).
	MemberGroup string
	BodyMax     int64 // default 64 KiB
	// RatePerSec and Burst limit one identity (token Subject) after its
	// token is accepted (default 2/s, burst 10).
	RatePerSec float64
	Burst      int
	// PreAuthRatePerSec and PreAuthBurst limit one peer address before
	// authentication (default 20/s, burst 40). X-Forwarded-For is never read.
	PreAuthRatePerSec float64
	PreAuthBurst      int
	Log               *slog.Logger
	Now               func() time.Time
	// Person and PersonClient take the console's token (its client id as azp)
	// on the person routes; both empty: only the bus client's token counts.
	Person       PersonVerifier
	PersonClient string
	// Realm answers the orphan check; nil: its routes answer 501.
	Realm Persons
	// Enrol writes the directory entry of a console person the directory does
	// not know yet, as an agent's login writes it (RT-6.43 step 1; the callout's
	// EnrolMember). It is called only for a token that passed the bus's member
	// group; nil: such a person stays unknown until an agent
	// of theirs logs in.
	Enrol func(ctx context.Context, id token.Identity) error
	// A person's own homes (ADR-023): how many one person owns (0: creating
	// is off), how long a retired home still counts, the plan B pieces a new
	// home starts with and the chat products a person may bind.
	HomesPerPerson   int
	HomesRetiredTerm time.Duration
	HomesBridges     []string
	// Rooms removes a halted or retired home's consumers at once (ADR-023
	// point 5); nil: nothing is swept, the consumers end by their inactive
	// threshold.
	Rooms RoomSweeper
	// Reads and PersonPrefix are the console's read of a home's posts (#796, ADR-015's
	// amendment of 2026-12-11): the consumers manager makes the login's one short-lived
	// consumer per read, and the person's NATS name is PersonPrefix + the anchor's token.
	// Reads nil or PersonPrefix "": `POST /v1/post-read` answers 501.
	Reads        PostReads
	PersonPrefix string
	// Presence reads what the caller's own agents state in their presence about the follow
	// (RT-6.54 step 8) and signed approvals (RT-6.52 step 13) for `GET /v1/my-agents`; nil: the rows say nothing about it.
	Presence PresenceReads
	// TrustHomes reads the homes a credential of who would name for the trust right (the callout's
	// TrustHomes over the directory's Persons, RT-6.52 step 10a), for `trust_homes` of
	// `GET /v1/my-agents`; who is the caller as the token presents them, its group claim included.
	// nil: nothing reads the list and `trust_homes` is null.
	TrustHomes func(ctx context.Context, who directory.Who) (homes []string, err error)
	// KeysChanged writes the person's key list record after a change (RT-6.55 step 4; the callout's
	// KeysRecordFor): skipped says why none was written. nil: the routes change the list and the
	// record follows at the person's next login or the next refresh.
	KeysChanged func(ctx context.Context, sub, anchor string) (skipped string, err error)
	// Relying is the one relying party id and origin a first key may be made for
	// (CB_AUTH_CONSOLE_RP_ID, CB_AUTH_CONSOLE_ORIGIN). Empty: registering a key answers 503; reading
	// and removing keys work all the same.
	Relying passkeys.Relying
}

// PresenceReads is the read of one agent's newest presence for the two follow flags (RT-6.54 step
// 8): whether its host follows its home's crown now and whether that host holds a live pin of its
// owner's key; and for the level of signed approvals in its home (RT-6.52 step 13) and the number of
// the foreign-requests record its host holds (#1495). ok is false for
// no presence, one that is not fresh, a "bye" and one that does not decode. anchor is the owner's
// anchor as the identity record holds it, agent the credential's name.
type PresenceReads interface {
	TrustFlags(ctx context.Context, anchor, agent string) (said directory.AgentPresence, ok bool, err error)
}

// RoomSweeper is the consumers manager's part in a halt or retirement.
type RoomSweeper interface {
	SweepChannel(ctx context.Context, channel string) error
}

// PostReads is the consumers manager's part in the console's read of a home's posts (#796,
// ADR-015's amendment of 2026-12-11): one short-lived consumer per read on BUS, delivering the
// home's posts onto the login's own subject. It checks the login too (its own record: a live
// login of this person), so a read is made only for a login that is reading right now.
type PostReads interface {
	EnsureRead(ctx context.Context, person, login string, id consumers.Identity, want consumers.ReadWant) (consumers.ReadMade, error)
}

const maxLimiters = 10000

type handler struct {
	cfg      Config
	verifier Verifier
	store    *directory.Store
	mux      *http.ServeMux

	homesMu sync.Mutex // one home create or accept at a time: the limit is a count
	keysMu  sync.Mutex // one change of a key list at a time while it is read, changed and written (not while its record is published)

	mu     sync.Mutex
	byAddr map[string]*rate.Limiter
	bySub  map[string]*rate.Limiter
	byRead map[string]*rate.Limiter // the reads of a home's posts, 30 a minute per person (#796)
}

// New returns the API's handler.
func New(cfg Config, verifier Verifier, store *directory.Store) (http.Handler, error) {
	if strings.Trim(cfg.AdminGroup, "/ ") == "" {
		return nil, errors.New("admin: the admin group must be set")
	}
	if err := token.CheckGroup(cfg.AdminGroup); err != nil {
		return nil, fmt.Errorf("admin: the admin group: %w", err)
	}
	if strings.Trim(cfg.MemberGroup, "/ ") == "" {
		return nil, errors.New("admin: the bus's member group must be set")
	}
	if cfg.BodyMax <= 0 {
		cfg.BodyMax = 64 << 10
	}
	if cfg.RatePerSec <= 0 {
		cfg.RatePerSec = 2
	}
	if cfg.Burst <= 0 {
		cfg.Burst = 10
	}
	if cfg.PreAuthRatePerSec <= 0 {
		cfg.PreAuthRatePerSec = 20
	}
	if cfg.PreAuthBurst <= 0 {
		cfg.PreAuthBurst = 40
	}
	if cfg.Log == nil {
		cfg.Log = slog.New(slog.DiscardHandler)
	}
	if cfg.Now == nil {
		cfg.Now = time.Now
	}
	if (cfg.PersonClient == "") != (cfg.Person == nil) {
		return nil, errors.New("admin: the person client and its verifier go together")
	}
	if verifier == nil || store == nil {
		return nil, errors.New("admin: verifier and store are required")
	}
	if cfg.Brake == nil {
		return nil, errors.New("admin: the emergency brake is required")
	}
	h := &handler{cfg: cfg, verifier: verifier, store: store, byAddr: map[string]*rate.Limiter{}, bySub: map[string]*rate.Limiter{}, byRead: map[string]*rate.Limiter{}}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/directory/channels", h.auth(anyPerson, h.listChannels))
	mux.HandleFunc("GET /v1/directory/channels/{name}", h.auth(anyPerson, h.getChannel))
	mux.HandleFunc("PUT /v1/directory/channels/{name}", h.auth(adminOnly, h.putChannel))
	mux.HandleFunc("PATCH /v1/directory/channels/{name}/members", h.auth(anyPerson, h.patchMembers))
	mux.HandleFunc("POST /v1/directory/init", h.auth(adminOnly, h.initDirectory))
	mux.HandleFunc("GET /v1/directory/pending", h.auth(adminOnly, h.listPending))
	mux.HandleFunc("POST /v1/directory/pending/{name}/confirm", h.auth(adminOnly, h.confirmPending))
	mux.HandleFunc("DELETE /v1/directory/pending/{name}", h.auth(adminOnly, h.dropPending))
	mux.HandleFunc("GET /v1/directory/accounts/mattermost/{name}", h.auth(adminOnly, h.getAccount))
	mux.HandleFunc("PUT /v1/directory/accounts/mattermost/{name}", h.auth(adminOnly, h.putAccount))
	mux.HandleFunc("DELETE /v1/directory/accounts/mattermost/{name}", h.auth(adminOnly, h.dropAccount))
	h.homeRoutes(mux)
	h.groupRoutes(mux)
	h.keysRoutes(mux)
	h.mux = mux
	return h, nil
}

func (h *handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	ip, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		ip = r.RemoteAddr
	}
	if ok, wait := h.allow(h.byAddr, ip, h.cfg.PreAuthRatePerSec, h.cfg.PreAuthBurst); !ok {
		retryAfter(w, wait)
		h.refuse(w, r, http.StatusTooManyRequests, "too many requests", "rate limit per address", nil)
		return
	}
	h.mux.ServeHTTP(w, r)
}

// allow takes one token from key's limiter in m; refused, the wait until one is free.
// A refused try takes no token: its reservation is cancelled, or each refusal would
// push the next one further back (#1883).
func (h *handler) allow(m map[string]*rate.Limiter, key string, perSec float64, burst int) (bool, time.Duration) {
	h.mu.Lock()
	defer h.mu.Unlock()
	l, ok := m[key]
	if !ok {
		if len(m) >= maxLimiters {
			clear(m)
		}
		l = rate.NewLimiter(rate.Limit(perSec), burst)
		m[key] = l
	}
	// one clock for the three: after `CancelAt`, a wait that has just passed returns nothing
	now := time.Now()
	r := l.ReserveN(now, 1)
	if !r.OK() {
		return false, time.Second // one token is always within the burst
	}
	if wait := r.DelayFrom(now); wait > 0 {
		r.CancelAt(now)
		return false, wait
	}
	return true, 0
}

// retryAfter names the wait in whole seconds, rounded up, at least one (#1883): the page
// waits as named instead of guessing.
func retryAfter(w http.ResponseWriter, wait time.Duration) {
	secs := int(math.Ceil(wait.Seconds()))
	if secs < 1 {
		secs = 1
	}
	w.Header().Set("Retry-After", strconv.Itoa(secs))
}

// refuse answers a 401, 403 or 429 and logs it: event, reason, remote
// address and, when known, the identity's sub and user name; never a token.
func (h *handler) refuse(w http.ResponseWriter, r *http.Request, code int, msg, reason string, id *token.Identity) {
	attrs := []any{"event", "request refused", "status", code, "reason", reason, "remote", r.RemoteAddr}
	if id != nil {
		attrs = append(attrs, "sub", id.Subject, "preferred_username", id.Owner)
	}
	level := slog.LevelInfo
	if id == nil && code == http.StatusTooManyRequests {
		level = slog.LevelDebug // a flood before the token is checked: not a line per request
	}
	h.cfg.Log.Log(r.Context(), level, "directory refusal", attrs...)
	fail(w, code, msg)
}

func fail(w http.ResponseWriter, code int, msg string) {
	reply(w, code, map[string]string{"error": msg})
}

func reply(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

type authed func(w http.ResponseWriter, r *http.Request, id token.Identity)

// routeKind says whose token a route takes.
type routeKind int

const (
	// adminOnly: the bus client's token and the admin group; the console's
	// token never, even of an administrator.
	adminOnly routeKind = iota
	// anyPerson: either client's token, any authenticated identity.
	anyPerson
	// consolePerson: the console's client's token only (its `azp`), never the bus client's: the
	// token a host's login holds is the bus client's, so no agent of a person acts as them on a
	// route of this kind (RT-6.55 step 4).
	consolePerson
)

// auth checks the bearer token by the route's kind.
func (h *handler) auth(kind routeKind, next authed) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		scheme, raw, _ := strings.Cut(r.Header.Get("Authorization"), " ")
		raw = strings.TrimSpace(raw)
		if !strings.EqualFold(scheme, "Bearer") || raw == "" {
			h.refuse(w, r, http.StatusUnauthorized, "a bearer token is required", "no bearer token", nil)
			return
		}
		id, ok := h.verify(w, r, kind, raw)
		if !ok {
			return
		}
		if ok, wait := h.allow(h.bySub, id.Subject, h.cfg.RatePerSec, h.cfg.Burst); !ok {
			retryAfter(w, wait)
			h.refuse(w, r, http.StatusTooManyRequests, "too many requests", "rate limit per identity", &id)
			return
		}
		// the brake before the login rule, which may enrol (write) an identity the directory
		// does not know yet; both read the store only after the rate limit per identity
		if !h.unbraked(w, r, id, h.viaPerson(raw)) {
			return
		}
		if h.viaPerson(raw) && !h.underRule(w, r, id) {
			return
		}
		if kind == adminOnly && !h.isAdmin(id) {
			h.refuse(w, r, http.StatusForbidden, "admin group required", "not in the admin group", &id)
			return
		}
		next(w, r, id)
	}
}

// brakeAnchor is the anchor the brake compares for the caller: the one the directory holds, and
// for an identity the directory does not know yet its username, the anchor its first login would
// write when the name is free (not checked here: a taken name holds it too, the safe side), so a
// line of that name holds it before any login (RT-6.39 step 4).
// An identity the directory knows is compared by its own anchor alone (#336). A read that fails is
// an error, never an unknown identity.
func (h *handler) brakeAnchor(ctx context.Context, id token.Identity) (string, error) {
	ident, _, ok, err := h.store.Identity(ctx, id.Subject)
	switch {
	case err != nil:
		return "", err
	case !ok:
		return id.Owner, nil
	}
	return ident.Anchor, nil
}

// cleanupRoutes are the routes an administrator's bus client token keeps under a line "*" of the
// emergency brake (RT-6.39 step 4): halting a home, taking away an account or a claim, and the
// directory reads that find them. Nothing that adds, lifts a halt, retires (it cannot be undone),
// hands a home on or reads a post; not the members route either, which takes only a home's owner
// and adds as well as removes.
var cleanupRoutes = map[string]bool{
	"POST /v1/admin/homes/{name}/halt":                true, // stops a home
	"DELETE /v1/directory/accounts/mattermost/{name}": true, // takes a chat account off its identity
	"DELETE /v1/directory/pending/{name}":             true, // drops a claim not yet confirmed
	"GET /v1/admin/homes/orphaned":                    true, // finds the homes whose owner is gone
	"GET /v1/directory/channels":                      true, // `authd dir show`
	"GET /v1/directory/channels/{name}":               true, // one home's record
	"GET /v1/directory/pending":                       true, // the claims to drop
	"GET /v1/directory/accounts/mattermost/{name}":    true, // the account to take off
}

// unbraked answers and returns false when the emergency brake holds the caller (RT-6.39 step 4),
// on every route kind: a key line of theirs (`sub:` or their anchor, brakeAnchor) 403,
// administrators included; a line "*" 403 too, except for a bus client token of an administrator
// (a console token carries no groups) on a route of cleanupRoutes; a configured brake file that
// cannot be read 503 for everyone. The directory is read only when
// the brake has a line, and a read that fails answers 503, never a yes.
func (h *handler) unbraked(w http.ResponseWriter, r *http.Request, id token.Identity, viaPerson bool) bool {
	if !h.cfg.Brake.Keyed() {
		return true
	}
	anchor, err := h.brakeAnchor(r.Context(), id)
	if err != nil {
		fail(w, http.StatusServiceUnavailable, "the directory could not be asked; try again later")
		return false
	}
	by := h.cfg.Brake.Cause(id.Subject, anchor)
	switch {
	case by == "":
		return true
	case by == brakeByAll && !viaPerson && h.isAdmin(id) && cleanupRoutes[r.Pattern]:
		h.cfg.Log.Info("emergency brake", "event", "administrator passes", "by", by, "owner", id.Owner, "sub", id.Subject, "anchor", anchor, "route", r.Pattern)
		return true
	}
	h.cfg.Log.Warn("emergency brake", "event", "held", "by", by, "owner", id.Owner, "sub", id.Subject, "anchor", anchor, "route", r.Pattern)
	if by == brakeByUnreadable {
		fail(w, http.StatusServiceUnavailable, "the emergency brake cannot be read")
		return false
	}
	h.refuse(w, r, http.StatusForbidden, brakeStopped, "emergency brake: "+by, &id)
	return false
}

// verify checks the token with the verifier of its client. An identity that
// came through the console's verifier loses its groups, so that nothing
// downstream (isAdmin, sees) can take it for an administrator.
func (h *handler) verify(w http.ResponseWriter, r *http.Request, kind routeKind, raw string) (token.Identity, bool) {
	var id token.Identity
	var err error
	viaPerson := h.viaPerson(raw)
	if !viaPerson && kind == consolePerson {
		h.refuse(w, r, http.StatusForbidden, "this route takes the console's token", "bus client token on a route for the console", nil)
		return id, false
	}
	if viaPerson {
		if kind == adminOnly {
			h.refuse(w, r, http.StatusForbidden, "this route takes the bus client's token", "console token on a route for the bus client", nil)
			return id, false
		}
		id, err = h.cfg.Person.VerifyRealm(r.Context(), raw)
	} else {
		id, err = h.verifier.Verify(r.Context(), raw)
	}
	switch {
	case errors.Is(err, token.ErrDirectory):
		fail(w, http.StatusServiceUnavailable, "the directory could not be asked; try again later")
		return id, false
	case err != nil:
		h.refuse(w, r, http.StatusUnauthorized, "token refused: "+err.Error(), "token refused: "+err.Error(), nil)
		return id, false
	}
	id.HomeClaim = id.Groups // a home's groups match by exact path only (ADR-043 point 2)
	if viaPerson {
		// The login rule's group check (CB_AUTH_MEMBER_GROUP, ADR-032 point 3, RT-6.50 step 1) reads the
		// groups, which go next: a console person outside the bus's group is outside the rule.
		if !token.InGroup(id.Groups, h.cfg.MemberGroup) {
			why := "you are not a member of the bus's group"
			h.refuse(w, r, http.StatusForbidden, "not under the bus's login rule: "+why, "console token outside the login rule: "+why, &id)
			return id, false
		}
		id.Groups = nil
	}
	return id, true
}

// viaPerson: the token is the console's client's (its `azp`, read unchecked;
// verify then checks it with that client's verifier).
func (h *handler) viaPerson(raw string) bool {
	return h.cfg.PersonClient != "" && token.Client(raw) == h.cfg.PersonClient
}

// underRule answers and returns false when a console token's person is
// outside the bus's own login rule (outsideRule): 403 with why, 503 when the
// directory could not be asked.
func (h *handler) underRule(w http.ResponseWriter, r *http.Request, id token.Identity) bool {
	why, err := h.outsideRule(r.Context(), id)
	switch {
	case errors.Is(err, token.ErrDirectory):
		fail(w, http.StatusServiceUnavailable, "the directory could not be asked; try again later")
	case err != nil:
		h.storeError(w, err)
	case why != "":
		h.refuse(w, r, http.StatusForbidden, "not under the bus's login rule: "+why, "console token outside the login rule: "+why, &id)
	default:
		return true
	}
	return false
}

// outsideRule says why a console token's person is outside the bus's own
// login rule (the owner's decision, ask n1:ai-agent-bus-dev:12489; RT-6.50
// step 1, ADR-032 point 3), "" when they are inside it. The console admits
// every token of its client; the person routes take only someone the agents'
// path would take: a token the realm vouches for (Keycloak), a directory that
// knows them as the agents' path leaves them after its login (RT-6.34, RT-6.39
// step 2): an identity of this `sub`, and its chat name held by that `sub` by
// the account index's strict rule, so an unconfirmed claim and a name moving
// between identities stay out (directory.ResolveName, RT-6.40 step 7).
func (h *handler) outsideRule(ctx context.Context, id token.Identity) (string, error) {
	if id.Owner == "" {
		return "the token names no username", nil
	}
	// no realm role is asked (#1191, ADR-032's addition of 2026-12-18): the member
	// group, checked in verify before the groups were dropped, says who uses the bus
	sub, state, why, err := h.boundName(ctx, id)
	if why != "" || err != nil {
		return why, err
	}
	switch {
	case state == directory.NamePending:
		return "your chat account's claim waits for an administrator's confirmation", nil
	case state == directory.NameMoving:
		return "your chat account's name is moving between identities", nil
	case state != directory.NameHeld || sub != id.Subject:
		return "your chat account is not bound to this login", nil
	}
	return "", nil
}

// boundName is who holds the person's chat name in the account index, after the
// enrolment a member the directory does not know yet is owed (RT-6.50 step 1): when the
// identity is unknown, or known but the index holds no name for it (an enrolment that
// stopped half way, the brake or the directory down, left it so), or holds it for this
// `sub` but not yet in the record (a sign-in of theirs is writing it now, #1537, or
// stopped there), Enrol runs, which is idempotent. why is set when the enrolment refuses.
func (h *handler) boundName(ctx context.Context, id token.Identity) (sub string, state directory.NameState, why string, err error) {
	_, _, known, err := h.store.Identity(ctx, id.Subject)
	if err != nil {
		return "", 0, "", err
	}
	if !known {
		if why, err = h.enrol(ctx, id); why != "" || err != nil {
			return "", 0, why, err
		}
	}
	sub, state, err = h.store.ResolveName(ctx, "mattermost", id.Owner)
	unfinished := state == directory.NameUnknown || state == directory.NameMoving && sub == id.Subject
	if err == nil && unfinished && known && h.cfg.Enrol != nil {
		if why, err = h.enrol(ctx, id); why != "" || err != nil {
			return "", 0, why, err
		}
		sub, state, err = h.store.ResolveName(ctx, "mattermost", id.Owner)
	}
	return sub, state, "", err
}

// enrol writes the entry of a member the directory does not know yet, on their
// first person route (RT-6.50 step 1): a member who has no home yet cannot log an
// agent in (#863), so the console is where they start. "" and nil when they are
// known now; without Enrol, or when the entry is refused, the reason.
func (h *handler) enrol(ctx context.Context, id token.Identity) (string, error) {
	if h.cfg.Enrol == nil {
		return "the directory does not know you yet: log an agent in once", nil
	}
	err := h.cfg.Enrol(ctx, id)
	switch {
	case err == nil:
		return "", nil
	case errors.Is(err, token.ErrDirectory):
		return "", err
	}
	h.cfg.Log.Info("a console person was not enrolled", "sub", id.Subject, "owner", id.Owner, "why", err.Error())
	return "the directory cannot enrol you: " + err.Error(), nil
}

func (h *handler) isAdmin(id token.Identity) bool {
	return token.InGroup(id.Groups, h.cfg.AdminGroup) // the approvers' rule (#376)
}

// decode reads the JSON body strictly; it answers and returns false on error.
func (h *handler) decode(w http.ResponseWriter, r *http.Request, into any) bool {
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, h.cfg.BodyMax))
	dec.DisallowUnknownFields()
	err := dec.Decode(into)
	if err == nil {
		if _, err2 := dec.Token(); err2 != io.EOF {
			err = errors.New("trailing data")
		}
	}
	if err != nil {
		var tooBig *http.MaxBytesError
		if errors.As(err, &tooBig) {
			fail(w, http.StatusRequestEntityTooLarge, "body too large")
		} else {
			fail(w, http.StatusBadRequest, "body is not the expected JSON")
		}
		return false
	}
	return true
}

func etag(rev uint64) string { return `"` + strconv.FormatUint(rev, 10) + `"` }

// parseRev reads If-Match: "<rev>".
func parseRev(v string) (uint64, bool) {
	v = strings.Trim(strings.TrimSpace(v), `"`)
	n, err := strconv.ParseUint(v, 10, 64)
	return n, err == nil && n > 0
}

func (h *handler) logWrite(id token.Identity, event, channel string, change any) {
	h.cfg.Log.Info("directory write", "event", event, "sub", id.Subject, "user", id.Owner,
		"channel", channel, "change", change)
}

func (h *handler) storeError(w http.ResponseWriter, err error) {
	switch {
	case errors.Is(err, directory.ErrConflict):
		fail(w, http.StatusConflict, "changed meanwhile; read again")
	case errors.Is(err, directory.ErrBadKey):
		fail(w, http.StatusBadRequest, "not a valid name or sub")
	case errors.Is(err, directory.ErrNotFound):
		fail(w, http.StatusNotFound, "not found")
	default:
		h.cfg.Log.Error("directory error", "reason", err.Error())
		fail(w, http.StatusInternalServerError, "directory error")
	}
}

// sees: an admin sees every channel; anyone else a public channel and the
// channels they own or are a member of (ADR-016 point 4: no one reads the
// member list of a private channel they are not in).
func (h *handler) sees(id token.Identity, c directory.Channel) bool {
	return h.isAdmin(id) || c.Public || c.Owner == id.Subject || slices.Contains(c.Members, id.Subject) ||
		(c.Offer != nil && c.Offer.To == id.Subject) // the receiver of a handover reads the record
}

func (h *handler) listChannels(w http.ResponseWriter, r *http.Request, id token.Identity) {
	chs, err := h.store.ListChannels(r.Context())
	if err != nil {
		h.storeError(w, err)
		return
	}
	chs = slices.DeleteFunc(chs, func(c directory.Channel) bool { return !h.sees(id, c) })
	reply(w, http.StatusOK, chs)
}

func (h *handler) getChannel(w http.ResponseWriter, r *http.Request, id token.Identity) {
	c, rev, ok, err := h.store.Channel(r.Context(), r.PathValue("name"))
	switch {
	case err != nil:
		h.storeError(w, err)
	case !ok || !h.sees(id, c): // a private channel one is not in looks missing
		fail(w, http.StatusNotFound, "no such channel")
	default:
		w.Header().Set("ETag", etag(rev))
		reply(w, http.StatusOK, c)
	}
}

type putBody struct {
	Owner    string            `json:"owner"`
	Public   bool              `json:"public"`
	Bindings map[string]string `json:"bindings"`
	// PlanB is read and ignored: a console or authd before 0.118.0 still sends
	// the key, and the strict decode would refuse it (ADR-032 point 1).
	PlanB   json.RawMessage   `json:"planb"`
	ChatIDs map[string]string `json:"chat_ids"`
}

func (h *handler) putChannel(w http.ResponseWriter, r *http.Request, id token.Identity) {
	name := r.PathValue("name")
	create := r.Header.Get("If-None-Match") == "*"
	ifMatch := r.Header.Get("If-Match")
	if !create && ifMatch == "" {
		fail(w, http.StatusPreconditionRequired, "If-None-Match: * (create) or If-Match: \"<revision>\" (update) required")
		return
	}
	var b putBody
	if !h.decode(w, r, &b) {
		return
	}
	ctx := r.Context()
	c := directory.Channel{Name: name, Owner: b.Owner, Public: b.Public, Bindings: b.Bindings, ChatIDs: b.ChatIDs}
	if create && b.Owner != "" && b.Owner != id.Subject { // no one becomes an owner without their own step (ADR-023 point 5)
		fail(w, http.StatusConflict, "a home for another person is an offer: POST /v1/admin/homes/{name}/offer")
		return
	}
	if create && b.Owner != "" {
		// The owner is the home's member, as on the Homes page (newHome): every grant reads
		// the members, never the owner, so a private home would be granted to nobody (#856).
		c.Members = []string{b.Owner}
	}
	var rev uint64
	if !create {
		var ok bool
		if rev, ok = h.overCurrent(w, r, b, &c, ifMatch); !ok {
			return
		}
	}
	n, err := h.store.PutChannel(ctx, c, rev)
	if err != nil {
		h.storeError(w, err)
		return
	}
	event, code := "channel updated", http.StatusOK
	if create {
		event, code = "channel created", http.StatusCreated
	}
	h.logWrite(id, event, name, map[string]any{"owner": c.Owner, "public": c.Public, "bindings": c.Bindings, "chat_ids": c.ChatIDs})
	w.Header().Set("ETag", etag(n))
	reply(w, code, c)
}

// overCurrent is putChannel's update: the revision read must be If-Match's,
// the owner stays (it changes only by a handover or the orphan offer), and
// what the body does not carry is kept: members, the halt, the retirement, the
// offer and the agent settings always, the plan B pieces and chat ids when it leaves them
// out. It answers and returns false on a refusal.
func (h *handler) overCurrent(w http.ResponseWriter, r *http.Request, b putBody, c *directory.Channel, ifMatch string) (uint64, bool) {
	want, ok := parseRev(ifMatch)
	if !ok {
		fail(w, http.StatusBadRequest, "If-Match must be a revision")
		return 0, false
	}
	cur, have, found, err := h.store.Channel(r.Context(), c.Name)
	switch {
	case err != nil:
		h.storeError(w, err)
		return 0, false
	case !found:
		fail(w, http.StatusNotFound, "no such channel")
		return 0, false
	case have != want:
		fail(w, http.StatusConflict, "stale revision; read again")
		return 0, false
	case cur.Retired != nil:
		fail(w, http.StatusConflict, "retired")
		return 0, false
	case b.Owner != cur.Owner:
		fail(w, http.StatusConflict, "the owner changes only by a handover or the orphan offer")
		return 0, false
	}
	c.Members = cur.Members
	c.Halt, c.Retired, c.Offer = cur.Halt, cur.Retired, cur.Offer // not the body's to change
	c.Agents = cur.Agents                                         // nor the agent settings: their own route sets them (ADR-029)
	c.Purpose = cur.Purpose                                       // nor the purpose, the owner's own route's (#771)
	if b.ChatIDs == nil {                                         // nor does one that sends no chat ids
		c.ChatIDs = cur.ChatIDs
	}
	return want, true
}

// initDirectory writes the directory's mark `meta.imported` (ADR-032 point 3),
// once, for an installation that has no import to make: with
// CB_AUTH_DIRECTORY_IMPORTED=true the login service then knows the bucket is
// the real one and not a lost one made anew. A second call is 409.
func (h *handler) initDirectory(w http.ResponseWriter, _ *http.Request, id token.Identity) {
	err := h.store.MarkImported(context.Background(), h.cfg.Now())
	switch {
	case errors.Is(err, directory.ErrConflict):
		fail(w, http.StatusConflict, "the directory is marked already")
		return
	case err != nil:
		h.storeError(w, err)
		return
	}
	h.logWrite(id, "init", "", map[string]any{"marked": true})
	reply(w, http.StatusOK, map[string]any{"marked": true})
}

func (h *handler) listPending(w http.ResponseWriter, r *http.Request, _ token.Identity) {
	ps, err := h.store.PendingEntries(r.Context())
	if err != nil {
		h.storeError(w, err)
		return
	}
	reply(w, http.StatusOK, ps)
}

func (h *handler) confirmPending(w http.ResponseWriter, r *http.Request, id token.Identity) {
	name := r.PathValue("name")
	ifMatch := r.Header.Get("If-Match")
	if ifMatch == "" {
		fail(w, http.StatusPreconditionRequired, "If-Match: \"<revision>\" of the pending entry required")
		return
	}
	rev, valid := parseRev(ifMatch)
	if !valid {
		fail(w, http.StatusBadRequest, "If-Match must be a revision")
		return
	}
	if err := h.store.ConfirmPending(r.Context(), name, id.Subject, rev); err != nil {
		h.storeError(w, err)
		return
	}
	h.logWrite(id, "pending confirmed", "", map[string]any{"name": name})
	reply(w, http.StatusOK, map[string]string{"confirmed": name})
}

func (h *handler) dropPending(w http.ResponseWriter, r *http.Request, id token.Identity) {
	name := r.PathValue("name")
	ifMatch := r.Header.Get("If-Match")
	if ifMatch == "" {
		fail(w, http.StatusPreconditionRequired, "If-Match: \"<revision>\" of the pending entry required")
		return
	}
	rev, valid := parseRev(ifMatch)
	if !valid {
		fail(w, http.StatusBadRequest, "If-Match must be a revision")
		return
	}
	if err := h.store.DeletePending(r.Context(), name, rev); err != nil {
		h.storeError(w, err)
		return
	}
	h.logWrite(id, "pending dropped", "", map[string]any{"name": name})
	reply(w, http.StatusOK, map[string]string{"dropped": name})
}

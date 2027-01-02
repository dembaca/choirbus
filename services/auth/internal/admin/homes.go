package admin

import (
	"bytes"
	"context"
	"errors"
	"io"
	"net/http"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// A person's own homes (ADR-023 points 2, 3 and 5; RT-6.50). The owner is always the
// token's `sub`, never a field of a body; every write is a read-modify-write
// over the record's revision, tried again when someone was faster.

const (
	maxWhy       = 200 // characters of a halt's reason
	writeRetries = 3
)

// deny is a refusal a step decides on: the status and the message.
type deny struct {
	code int
	msg  string
}

// homeStep changes c, which is the record as read (exists: it was found).
// It does the role check too. nil, nil: go on and write.
type homeStep func(ctx context.Context, c *directory.Channel, exists bool) (*deny, error)

func (h *handler) homeRoutes(mux *http.ServeMux) {
	mux.HandleFunc("POST /v1/homes", h.auth(anyPerson, h.createHome))
	mux.HandleFunc("GET /v1/homes", h.auth(anyPerson, h.listHomes))
	mux.HandleFunc("GET /v1/my-agents", h.auth(anyPerson, h.myAgents))
	mux.HandleFunc("POST /v1/post-read", h.auth(consolePerson, h.postRead)) // #796, ADR-015's amendment
	mux.HandleFunc("PUT /v1/homes/{name}/bridges", h.auth(anyPerson, h.homeBridges))
	mux.HandleFunc("PUT /v1/homes/{name}/agents", h.auth(anyPerson, h.homeAgents))
	mux.HandleFunc("PUT /v1/homes/{name}/purpose", h.auth(anyPerson, h.homePurpose))
	mux.HandleFunc("POST /v1/homes/{name}/halt", h.auth(anyPerson, h.haltHome))
	mux.HandleFunc("DELETE /v1/homes/{name}/halt", h.auth(anyPerson, h.liftHalt))
	mux.HandleFunc("POST /v1/homes/{name}/retire", h.auth(anyPerson, h.retireHome))
	mux.HandleFunc("POST /v1/homes/{name}/handover", h.auth(anyPerson, h.handOver))
	mux.HandleFunc("DELETE /v1/homes/{name}/handover", h.auth(anyPerson, h.withdrawHandover))
	mux.HandleFunc("POST /v1/homes/{name}/accept", h.auth(anyPerson, h.acceptHome))
	mux.HandleFunc("DELETE /v1/homes/{name}/offer", h.auth(anyPerson, h.declineHome))
	h.adminHomeRoutes(mux)
}

// writeHome runs step over the record of name and writes the result,
// trying again on a lost race up to writeRetries times, then 409.
func (h *handler) writeHome(w http.ResponseWriter, r *http.Request, id token.Identity, name, event string, change any, step homeStep) {
	h.writeHomeSweeping(w, r, id, name, event, change, step, false)
}

// writeHomeSweeping is writeHome that, when sweep is set and the write
// went through, has the home's consumers removed at once (ADR-023 point 5,
// RT-6.50 step 8): a halt or a retirement must not wait for the consumers'
// inactive threshold. Never set for a lifted halt.
func (h *handler) writeHomeSweeping(w http.ResponseWriter, r *http.Request, id token.Identity, name, event string, change any, step homeStep, sweep bool) {
	h.writeHomeThen(w, r, id, name, event, change, step, sweep, nil)
}

// afterPut is what follows a home's write: the sweep of its consumers and the
// mandates naming it, then the caller's check; true when the check's deny has
// answered.
func (h *handler) afterPut(w http.ResponseWriter, r *http.Request, id token.Identity, name string, sweep bool, after func(context.Context) *deny) bool {
	if sweep {
		h.sweepHome(r, name)
		h.dropMandatesNaming(context.WithoutCancel(r.Context()), name)
	}
	if after == nil {
		return false
	}
	d := after(r.Context())
	if d != nil {
		h.denied(w, r, id, d)
	}
	return d != nil
}

// writeHomeThen is writeHomeSweeping with a check after the write went
// through: a deny from it answers instead of the home (the write stays; the
// check has undone what it must). The agents route uses it to look at the
// home a mandate names once the mandate is written (#1134).
func (h *handler) writeHomeThen(w http.ResponseWriter, r *http.Request, id token.Identity, name, event string, change any, step homeStep, sweep bool, after func(context.Context) *deny) {
	ctx := r.Context()
	for range writeRetries {
		c, rev, found, err := h.store.Channel(ctx, name)
		if err != nil {
			h.storeError(w, err)
			return
		}
		if !found {
			c = directory.Channel{Name: name}
		}
		if d, err := step(ctx, &c, found); err != nil {
			h.storeError(w, err)
			return
		} else if d != nil {
			h.denied(w, r, id, d)
			return
		}
		n, err := h.store.PutChannel(ctx, c, rev)
		if errors.Is(err, directory.ErrConflict) {
			continue
		}
		if err != nil {
			h.storeError(w, err)
			return
		}
		h.logWrite(id, event, name, change)
		if h.afterPut(w, r, id, name, sweep, after) {
			return
		}
		w.Header().Set("ETag", etag(n))
		code := http.StatusOK
		if !found {
			code = http.StatusCreated
		}
		reply(w, code, c)
		return
	}
	fail(w, http.StatusConflict, "changed meanwhile; read again")
}

// sweepHome removes the home's consumers in the background: the record is
// written, so the request neither fails nor waits for it, and the sweep
// outlives the request's context. A failure is logged; the consumers then
// end by their inactive threshold and are not made again, since the
// credential grants nothing in the home.
func (h *handler) sweepHome(r *http.Request, name string) {
	if h.cfg.Rooms == nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), 10*time.Second)
	go func() {
		defer cancel()
		if err := h.cfg.Rooms.SweepChannel(ctx, name); err != nil {
			h.cfg.Log.Warn("home's consumers not swept", "channel", name, "reason", err.Error())
		}
	}()
}

func (h *handler) denied(w http.ResponseWriter, r *http.Request, id token.Identity, d *deny) {
	if d.code == http.StatusForbidden {
		h.refuse(w, r, d.code, d.msg, d.msg, &id)
		return
	}
	fail(w, d.code, d.msg)
}

// ownerStep is the owner's role check before a write: 404 to whoever does
// not see the home, 403 to whoever sees it but does not own it, 409 over a
// retired one.
func (h *handler) ownerStep(id token.Identity, edit homeStep) homeStep {
	return func(ctx context.Context, c *directory.Channel, exists bool) (*deny, error) {
		switch {
		case !exists || !h.sees(id, *c):
			return &deny{http.StatusNotFound, "no such channel"}, nil
		case c.Owner == "" || c.Owner != id.Subject:
			return &deny{http.StatusForbidden, "only the home's owner may do this"}, nil
		case c.Retired != nil:
			return &deny{http.StatusConflict, "retired"}, nil
		}
		return edit(ctx, c, exists)
	}
}

// receiverStep is the role check of the one an offer is for.
func (h *handler) receiverStep(id token.Identity, edit homeStep) homeStep {
	return func(ctx context.Context, c *directory.Channel, exists bool) (*deny, error) {
		switch {
		case !exists || !h.sees(id, *c):
			return &deny{http.StatusNotFound, "no such channel"}, nil
		case c.Offer == nil || c.Offer.To != id.Subject:
			return &deny{http.StatusForbidden, "the home is not offered to you"}, nil
		case c.Retired != nil:
			return &deny{http.StatusConflict, "retired"}, nil
		}
		return edit(ctx, c, exists)
	}
}

// homesHeld counts what a person's limit counts: the homes they own that are
// not retired, and the retired ones whose retirement is within the term. An
// offer to them counts only once accepted.
func (h *handler) homesHeld(chs []directory.Channel, sub string) int {
	now, n := h.cfg.Now(), 0
	for _, c := range chs {
		switch {
		case c.Owner != sub:
		case c.Retired == nil, now.Sub(c.Retired.At) < h.cfg.HomesRetiredTerm:
			n++
		}
	}
	return n
}

// underLimit is nil when sub may hold one more home.
func (h *handler) underLimit(ctx context.Context, sub string) (*deny, error) {
	chs, err := h.store.ListChannels(ctx)
	if err != nil {
		return nil, err
	}
	if h.homesHeld(chs, sub) >= h.cfg.HomesPerPerson {
		return &deny{http.StatusForbidden, "home limit reached"}, nil
	}
	return nil, nil
}

// noBridgesWhy is the refusal of a binding where the service offers none
// (CB_AUTH_HOMES_BRIDGES unset): the console shows it to the person, who could
// not tell that from the general rule (#1195).
const noBridgesWhy = "bridges: this installation binds no home to a chat (CB_AUTH_HOMES_BRIDGES is unset): " +
	"make the home without one, or ask your operator"

// checkBridges is nil when each product is offered and none is named twice.
func (h *handler) checkBridges(bridges []string) *deny {
	if len(bridges) > 0 && len(h.cfg.HomesBridges) == 0 {
		return &deny{http.StatusBadRequest, noBridgesWhy}
	}
	for i, p := range bridges {
		if !slices.Contains(h.cfg.HomesBridges, p) || slices.Contains(bridges[:i], p) {
			return &deny{http.StatusBadRequest, "bridges: each product at most once, and only one the service offers"}
		}
	}
	return nil
}

type homeBody struct {
	Name    string   `json:"name"`
	Bridges []string `json:"bridges"`
	Purpose string   `json:"purpose"`
}

// purposeWhy is the refusal of a purpose that is not ValidPurpose.
const purposeWhy = "purpose: at most 200 characters, no control characters"

func (h *handler) createHome(w http.ResponseWriter, r *http.Request, id token.Identity) {
	if h.cfg.HomesPerPerson == 0 {
		h.refuse(w, r, http.StatusForbidden, "creating homes is off", "creating homes is off", &id)
		return
	}
	var b homeBody
	if !h.decode(w, r, &b) {
		return
	}
	if !directory.ValidChannel(b.Name) {
		fail(w, http.StatusBadRequest, "not a valid name")
		return
	}
	if d := h.checkBridges(b.Bridges); d != nil {
		fail(w, d.code, d.msg)
		return
	}
	if b.Purpose = strings.TrimSpace(b.Purpose); !directory.ValidPurpose(b.Purpose) {
		fail(w, http.StatusBadRequest, purposeWhy)
		return
	}
	// The count and the write go together under the lock: two creates of one
	// person cannot both pass the limit.
	h.homesMu.Lock()
	defer h.homesMu.Unlock()
	h.writeHome(w, r, id, b.Name, "home created", map[string]any{"bridges": b.Bridges}, h.newHome(id, b))
}

func (h *handler) newHome(id token.Identity, b homeBody) homeStep {
	return func(ctx context.Context, c *directory.Channel, exists bool) (*deny, error) {
		if exists { // retired or not: the name stays taken
			return &deny{http.StatusConflict, "name taken"}, nil
		}
		if d, err := h.underLimit(ctx, id.Subject); d != nil || err != nil {
			return d, err
		}
		*c = directory.Channel{Name: b.Name, Owner: id.Subject, Members: []string{id.Subject},
			Purpose: b.Purpose}
		for _, p := range b.Bridges {
			if c.Bindings == nil {
				c.Bindings = map[string]string{}
			}
			c.Bindings[p] = b.Name
		}
		return nil, nil
	}
}

func (h *handler) listHomes(w http.ResponseWriter, r *http.Request, id token.Identity) {
	chs, err := h.store.ListChannels(r.Context())
	if err != nil {
		h.storeError(w, err)
		return
	}
	// the homes the caller's token's groups give (ADR-043 point 5, RT-6.61): from its claim only
	via, err := h.store.GroupHomes(r.Context(), chs, directory.Who{Sub: id.Subject, Claim: id.HomeClaim})
	if err != nil {
		h.storeError(w, err)
		return
	}
	owned, offered, member := h.sortHomes(chs, id.Subject, via)
	// A member's row names only the owner (#927): the other members, the halt's and the
	// retirement's people are not hers to read here, so those records go in no lookup.
	known := slices.Concat(owned, offered)
	for _, m := range member {
		known = append(known, directory.Channel{Owner: m.Owner})
	}
	names, err := h.namesOf(r.Context(), known)
	if err != nil {
		h.storeError(w, err)
		return
	}
	h.ownerAnchors(r.Context(), member)
	// limit and held let a page say "3 of 5"; limit 0: creating homes is off; retired_term_sec
	// lets it say until when a retired home still counts (retired.at plus the term, #1264)
	out := map[string]any{"owned": owned, "offered": offered, "member": member, "names": names,
		"limit": h.cfg.HomesPerPerson, "held": h.homesHeld(chs, id.Subject),
		"retired_term_sec": int64(h.cfg.HomesRetiredTerm / time.Second)}
	// for the owner alone, so from the owned records only
	h.addMemberAnchors(r.Context(), out, owned)
	if gone := retiredNames(chs, id.Subject); len(gone) > 0 {
		out["retired_names"] = gone
	}
	if err := h.addChatPeople(r.Context(), out, id.Subject, owned, memberChannels(chs, member)); err != nil {
		h.storeError(w, err)
		return
	}
	anchor, err := h.anchorToken(r.Context(), id.Subject)
	if err != nil {
		h.storeError(w, err)
		return
	}
	if anchor != "" {
		out["anchor"] = anchor
	}
	reply(w, http.StatusOK, out)
}

// addMemberAnchors puts `member_anchors` into the list's answer: the `sub` of every member of the
// caller's owned homes to that person's anchor as the identity record holds it (anchorRaw, a dot
// kept), the form a host reads a person's `<bus>.hu.<home>.<anchor>` post as and names them by
// (#1495, ADR-045 point 5, RT-6.50 step 4). The caller passes owned homes only. A member the
// directory holds no anchor for, or whose identity cannot be read now, is left out: the page then
// cannot confirm that person, and the rest of the list is still the caller's. Left out while it
// would be empty.
func (h *handler) addMemberAnchors(ctx context.Context, out map[string]any, owned []directory.Channel) {
	anchors := map[string]string{}
	for _, sub := range liveMembers(owned) {
		if anchor, err := h.anchorRaw(ctx, sub); err == nil && anchor != "" {
			anchors[sub] = anchor
		}
	}
	if len(anchors) > 0 {
		out["member_anchors"] = anchors
	}
}

// retiredNames are the names of the retired homes sub owns or is on the member list of, without
// the term: a page that missed a retirement still learns it and drops the home (#1859, RT-6.52
// step 1b). Never anyone else's, so a name sub was never in is as unknown as one nobody has. The
// groups give nothing here: nothing says whether sub held one while the home was open.
func retiredNames(chs []directory.Channel, sub string) []string {
	var names []string
	for _, c := range chs {
		if c.Retired != nil && (c.Owner == sub || slices.Contains(c.Members, sub)) {
			names = append(names, c.Name)
		}
	}
	slices.Sort(names)
	return names
}

// liveMembers are the members of the homes that are not retired (a retired home has no posts),
// each once.
func liveMembers(chs []directory.Channel) []string {
	var subs []string
	for _, c := range chs {
		if c.Retired == nil {
			subs = append(subs, c.Members...)
		}
	}
	slices.Sort(subs)
	return slices.Compact(subs)
}

// appendMember adds the row of a home the caller belongs to, directly or through the groups, and
// nothing for one they do not.
func appendMember(rows []memberHome, c directory.Channel, sub string, groups []string) []memberHome {
	direct := slices.Contains(c.Members, sub)
	if !direct && groups == nil {
		return rows
	}
	return append(rows, memberHome{Name: c.Name, Owner: c.Owner, State: homeState(c), Public: c.Public, Direct: direct, Groups: groups})
}

// sortHomes sorts the homes into the caller's own, those offered to them and those they belong to,
// directly or through the groups via gives (ADR-043 point 9: a direct member stays one).
func (h *handler) sortHomes(chs []directory.Channel, sub string, via map[string][]string) (owned, offered []directory.Channel, member []memberHome) {
	owned, offered, member = []directory.Channel{}, []directory.Channel{}, []memberHome{}
	now := h.cfg.Now()
	for _, c := range chs {
		switch {
		case c.Owner == sub:
			// a retired home leaves the owner's list once its term, the time it still counts at
			// the limit (homesHeld), is over; until then it shows, so the person sees what counts
			if c.Retired == nil || now.Sub(c.Retired.At) < h.cfg.HomesRetiredTerm {
				owned = append(owned, c)
			}
		case c.Retired != nil:
			// a retired home is in no other person's list (ADR-032 point 6): its offer cannot be
			// accepted and a membership of it cannot be removed any more (members.go)
		case c.Offer != nil && c.Offer.To == sub:
			offered = append(offered, c)
		default:
			member = appendMember(member, c, sub, via[c.Name])
		}
	}
	return owned, offered, member
}

// anchorToken is the caller's own anchor as one subject token ("." becomes "~", as the callout's
// owner token and the login's own record have it): what the console names in a trust object's subject
// for a person it holds no record of (a person outside the operators' group who pins their own key,
// ADR-024 amendment of 2026-12-13, RT-6.52). It is read from the identity of the verified token's `sub` and from nothing else: never
// a request parameter, never the login name (a held or renamed name differs from it), never another
// login's. "" when the directory holds no anchor for the caller yet: the field is then left out.
func (h *handler) anchorToken(ctx context.Context, sub string) (string, error) {
	anchor, err := h.anchorRaw(ctx, sub)
	return strings.ReplaceAll(anchor, ".", "~"), err
}

// anchorRaw is the anchor the identity record of `sub` holds, as it is (a dot stays a dot): the
// form the callout writes into an agent's login record as its owner (`Attestation.Owner.Anchor`,
// `directory.AgentTrust.Owner`) and every host reads there. "" when the directory holds none.
func (h *handler) anchorRaw(ctx context.Context, sub string) (string, error) {
	id, _, ok, err := h.store.Identity(ctx, sub)
	if err != nil || !ok {
		return "", err
	}
	return id.Anchor, nil
}

// myAgentRow is one of the caller's own agents that holds a credential now (#927): the name its
// credential carries (a hash on NATS), its readable name when the credential's attestation had
// one, its home as attested, and when that credential was issued. Nothing of the record's
// trusted anchors, channels or expiry.
type myAgentRow struct {
	Name      string `json:"name"`
	Alias     string `json:"alias,omitempty"` // "" (left out) before the agent's first credential of 0.121.0
	Home      string `json:"home"`
	LastLogin int64  `json:"last_login"` // Unix seconds, 0 when the record does not say
	// What the agent's own fresh presence states (RT-6.54 step 8, since 0.123.0): its host follows
	// its home's crown now, and its host holds a live pin of the caller's key. Self-stated by
	// the caller's own agents, for the caller only. Left out, both, while the presence is not
	// read, not fresh or unreadable: "not known", never "no".
	Follows *bool `json:"follows,omitempty"`
	Pinned  *bool `json:"pinned,omitempty"`
	// The level of signed approvals in the agent's home by the same presence (RT-6.52 step 13, since
	// 0.132.0); left out too for a host without pins, an older one and a malformed statement.
	Approvals *directory.AgentApprovals `json:"approvals,omitempty"`
	// The number of the person's foreign-requests record in force at the agent's host, by the same
	// presence (RT-6.52 step 13, since 0.132.0; #1495); left out too for none and a malformed statement.
	ForeignRequests *directory.AgentForeignRequests `json:"foreign_requests,omitempty"`
}

// flagsWait bounds the presence reads of one `GET /v1/my-agents`: the list never waits longer
// for what is a label.
const flagsWait = 2 * time.Second

// withFlags adds what each row's presence states (RT-6.54 step 8, RT-6.52 step 13). A read that fails
// costs that row's flags (and, once the time is up, the remaining rows'), never the list.
func (h *handler) withFlags(ctx context.Context, anchor string, rows []myAgentRow) {
	if h.cfg.Presence == nil || len(rows) == 0 {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, flagsWait)
	defer cancel()
	for i := range rows {
		said, ok, err := h.cfg.Presence.TrustFlags(ctx, anchor, rows[i].Name)
		if err != nil {
			h.cfg.Log.Warn("my agents: a presence was not read", "reason", err.Error())
			if ctx.Err() != nil {
				return
			}
			continue
		}
		if ok {
			rows[i].Follows, rows[i].Pinned, rows[i].Approvals = &said.Follows, &said.Pinned, said.Approvals
			rows[i].ForeignRequests = said.ForeignRequests
		}
	}
}

// myAgents lists the caller's own agents (#927, RT-6.50 step 4): the unexpired trust-index records whose owner
// is the anchor of the verified token's `sub`, never another person's and never a parameter.
// An agent only trusts her is no agent of hers. It lists the credentials held now (at most
// 15 minutes old), so an empty list says "none signed in now", not "none".
func (h *handler) myAgents(w http.ResponseWriter, r *http.Request, id token.Identity) {
	who, _, ok, err := h.store.Identity(r.Context(), id.Subject)
	if err != nil {
		h.storeError(w, err)
		return
	}
	rows := []myAgentRow{}
	if ok && who.Anchor != "" {
		recs, err := h.store.AgentsOf(r.Context(), who.Anchor, time.Now())
		if err != nil {
			h.storeError(w, err)
			return
		}
		for _, a := range recs {
			rows = append(rows, myAgentRow{Name: a.Agent, Alias: a.Alias, Home: a.Home, LastLogin: a.Iat})
		}
		h.withFlags(r.Context(), who.Anchor, rows)
	}
	reply(w, http.StatusOK, myAgentsReply{Agents: rows, TrustHomes: h.trustHomes(r.Context(), id)})
}

// myAgentsReply is the answer of `GET /v1/my-agents`. TrustHomes (`trust_homes`, from 0.134.0) are
// the homes a credential of the caller names for the trust right (Config.TrustHomes, RT-6.52 step
// 10a): the key is always there, so a reader tells four cases apart: no key (a login service
// before 0.134.0), null (the list could not be read just now), `[]` (read, and no home) and a
// list. The list is no right: only what the session's credential names counts.
type myAgentsReply struct {
	Agents     []myAgentRow `json:"agents"`
	TrustHomes *[]string    `json:"trust_homes"`
}

// trustHomes reads the list for `trust_homes` with the caller as the token presents them: the
// `sub` and the token's whole group claim (HomeClaim, which verify keeps when it drops a console
// token's Groups), the same two a credential's trust right is read with (the callout's whoOf).
// A read that fails costs the list, never the agents: nil, which is null in the answer, and the
// error in the log. A list that was read is never nil.
func (h *handler) trustHomes(ctx context.Context, id token.Identity) *[]string {
	if h.cfg.TrustHomes == nil {
		return nil
	}
	homes, err := h.cfg.TrustHomes(ctx, directory.Who{Sub: id.Subject, Claim: id.HomeClaim})
	if err != nil {
		h.cfg.Log.Error("my agents: the homes of the trust right were not read", "sub", id.Subject, "reason", err.Error())
		return nil
	}
	list := append([]string{}, homes...)
	return &list
}

// homeState is "active", "halted" or "retired", as the home's record words it.
func homeState(c directory.Channel) string {
	closed, ok := c.Closed()
	if !ok {
		return "active"
	}
	state, _, _ := closed.Words()
	return state
}

// memberHome is a home the caller belongs to and neither owns nor is offered (#927): its name,
// its owner's sub, its state and whether it is public (#1518), read-only; nothing else of the record (no members, bindings,
// chat ids, halt or offer). OwnerAnchor is the owner's anchor as the identity record holds it,
// a dot kept (never the subject token with "~"): the form the agents in the home read from the
// owner's agents' login records, and so what a follow record of the caller must name as the
// person whose crown is followed (ADR-030 point 3, RT-6.54: a host compares the two as they
// are); left out while the directory holds no anchor for the owner.
type memberHome struct {
	Name        string `json:"name"`
	Owner       string `json:"owner"`
	OwnerAnchor string `json:"owner_anchor,omitempty"`
	State       string `json:"state"`
	Public      bool   `json:"public"`
	// Direct: in the home's members; Groups: the home's groups, by path, through which the
	// caller's token belongs to it now (ADR-043 points 5 and 9). A direct member stays one.
	Direct bool     `json:"direct"`
	Groups []string `json:"groups,omitempty"`
}

// namesOf maps every `sub` the records name (owner, members, the halt's,
// the retirement's and the offer's people) to the name its identity last
// logged in with, so a page shows people, not subs (ADR-023 point 2: the
// owner beside the home's name). The caller may read these records' members
// already (RT-6.40 step 3, the receiver of an offer by ADR-023's exception);
// a `sub` the directory does not know is left out.
func (h *handler) namesOf(ctx context.Context, chs []directory.Channel) (map[string]string, error) {
	out := map[string]string{}
	for _, c := range chs {
		subs := slices.Concat([]string{c.Owner}, c.Members)
		if c.Halt != nil {
			subs = append(subs, c.Halt.By)
		}
		if c.Retired != nil {
			subs = append(subs, c.Retired.By)
		}
		if c.Offer != nil {
			subs = append(subs, c.Offer.To, c.Offer.By)
		}
		for _, sub := range subs {
			if _, done := out[sub]; done || sub == "" {
				continue
			}
			p, _, ok, err := h.store.Identity(ctx, sub)
			if errors.Is(err, directory.ErrBadKey) {
				continue
			} else if err != nil {
				return nil, err
			}
			if ok && p.Display != "" {
				out[sub] = p.Display
			}
		}
	}
	return out, nil
}

type bridgesBody struct {
	Bridges []string `json:"bridges"`
}

type purposeBody struct {
	Purpose *string `json:"purpose"`
}

// homePurpose sets what the owner's home is for (#771); "" clears it. Also
// while the home is halted: it names the home, it lets nothing through.
func (h *handler) homePurpose(w http.ResponseWriter, r *http.Request, id token.Identity) {
	var b purposeBody
	if !h.decode(w, r, &b) {
		return
	}
	if b.Purpose == nil {
		fail(w, http.StatusBadRequest, "purpose: a string, \"\" clears it")
		return
	}
	purpose := strings.TrimSpace(*b.Purpose)
	if !directory.ValidPurpose(purpose) {
		fail(w, http.StatusBadRequest, purposeWhy)
		return
	}
	h.writeHome(w, r, id, r.PathValue("name"), "home purpose set", map[string]any{"purpose": purpose},
		h.ownerStep(id, func(_ context.Context, c *directory.Channel, _ bool) (*deny, error) {
			c.Purpose = purpose
			return nil, nil
		}))
}

func (h *handler) homeBridges(w http.ResponseWriter, r *http.Request, id token.Identity) {
	var b bridgesBody
	if !h.decode(w, r, &b) {
		return
	}
	if d := h.checkBridges(b.Bridges); d != nil {
		fail(w, d.code, d.msg)
		return
	}
	name := r.PathValue("name")
	h.writeHome(w, r, id, name, "home bridges set", b.Bridges, h.ownerStep(id, func(_ context.Context, c *directory.Channel, _ bool) (*deny, error) {
		had := c.Bindings["mattermost"] != ""
		c.Bindings, c.ChatIDs = h.bridged(*c, b.Bridges)
		if had && c.Bindings["mattermost"] == "" {
			c.Agents = c.Agents.WithoutMandate() // an unbound home's mandate ends (ADR-023 point 6)
		}
		return nil, nil
	}))
}

// bridged is the record's bindings and chat ids with exactly the listed
// products among those the service manages: a kept product keeps its
// binding, a new one is bound to the home's name, a dropped one loses its
// binding and its chat id. Products the service does not manage (an
// administrator's) stay as they are.
func (h *handler) bridged(c directory.Channel, bridges []string) (map[string]string, map[string]string) {
	binds, ids := map[string]string{}, map[string]string{}
	for p, v := range c.Bindings {
		if !slices.Contains(h.cfg.HomesBridges, p) {
			binds[p] = v
		}
	}
	for p, v := range c.ChatIDs {
		if !slices.Contains(h.cfg.HomesBridges, p) || slices.Contains(bridges, p) {
			ids[p] = v
		}
	}
	for _, p := range bridges {
		binds[p] = c.Name
		if v, ok := c.Bindings[p]; ok {
			binds[p] = v
		}
	}
	return nilIfEmpty(binds), nilIfEmpty(ids)
}

func nilIfEmpty(m map[string]string) map[string]string {
	if len(m) == 0 {
		return nil
	}
	return m
}

type whyBody struct {
	Why string `json:"why"`
}

// decodeWhy reads an optional body {"why": ...}; an empty body is no reason.
func (h *handler) decodeWhy(w http.ResponseWriter, r *http.Request) (string, bool) {
	var b whyBody
	if r.ContentLength != 0 {
		raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, h.cfg.BodyMax))
		if err != nil {
			fail(w, http.StatusRequestEntityTooLarge, "body too large")
			return "", false
		}
		if len(bytes.TrimSpace(raw)) > 0 {
			r.Body = io.NopCloser(bytes.NewReader(raw))
			r.ContentLength = int64(len(raw))
			if !h.decode(w, r, &b) {
				return "", false
			}
		}
	}
	if utf8.RuneCountInString(b.Why) > maxWhy {
		fail(w, http.StatusBadRequest, "why: at most 200 characters")
		return "", false
	}
	return b.Why, true
}

func (h *handler) haltHome(w http.ResponseWriter, r *http.Request, id token.Identity) {
	why, ok := h.decodeWhy(w, r)
	if !ok {
		return
	}
	h.writeHomeSweeping(w, r, id, r.PathValue("name"), "home halted", map[string]any{"why": why}, h.ownerStep(id, func(_ context.Context, c *directory.Channel, _ bool) (*deny, error) {
		if c.Halt != nil {
			return &deny{http.StatusConflict, "already halted"}, nil
		}
		c.Halt = &directory.Halt{By: id.Subject, At: h.cfg.Now(), Why: why}
		c.Agents = c.Agents.WithoutMandate() // a halt ends the mandate (ADR-023 point 6)
		return nil, nil
	}), true)
}

func (h *handler) liftHalt(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.writeHome(w, r, id, r.PathValue("name"), "home halt lifted", nil, h.ownerStep(id, func(_ context.Context, c *directory.Channel, _ bool) (*deny, error) {
		switch {
		case c.Halt == nil:
			return &deny{http.StatusConflict, "not halted"}, nil
		case c.Halt.Admin:
			return &deny{http.StatusForbidden, "an administrator's halt is lifted only by an administrator"}, nil
		}
		c.Halt = nil
		return nil, nil
	}))
}

func (h *handler) retireHome(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.writeHomeSweeping(w, r, id, r.PathValue("name"), "home retired", nil, h.ownerStep(id, func(_ context.Context, c *directory.Channel, _ bool) (*deny, error) {
		c.Retired = &directory.Retired{By: id.Subject, At: h.cfg.Now()}
		c.Agents = c.Agents.WithoutMandate()
		c.Offer = nil
		return nil, nil
	}), true)
}

type toBody struct {
	To string `json:"to"`
}

// resolvePerson turns a chat username into a `sub` as the members route
// does: a name no one holds is 404, one that is moving or unconfirmed 409.
func (h *handler) resolvePerson(ctx context.Context, name string) (string, *deny, error) {
	ns, no, err := h.resolveName(ctx, name, false, nil)
	switch {
	case err != nil:
		return "", nil, err
	case no == nil:
		return ns.Sub, nil, nil
	case no.Code == "moving" || no.Code == "pending":
		return "", &deny{http.StatusConflict, no.Reason}, nil
	}
	return "", &deny{http.StatusNotFound, "no such person"}, nil
}

func (h *handler) handOver(w http.ResponseWriter, r *http.Request, id token.Identity) {
	var b toBody
	if !h.decode(w, r, &b) {
		return
	}
	to := ""
	h.writeHome(w, r, id, r.PathValue("name"), "home handover offered", map[string]any{"to": b.To}, h.ownerStep(id, func(ctx context.Context, c *directory.Channel, _ bool) (*deny, error) {
		if to == "" { // once, not again on a retry
			sub, d, err := h.resolvePerson(ctx, b.To)
			if d != nil || err != nil {
				return d, err
			}
			to = sub
		}
		if to == c.Owner {
			return &deny{http.StatusBadRequest, "the home is yours already"}, nil
		}
		c.Offer = &directory.Offer{To: to, By: id.Subject, At: h.cfg.Now()}
		return nil, nil
	}))
}

func (h *handler) withdrawHandover(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.writeHome(w, r, id, r.PathValue("name"), "home handover withdrawn", nil, h.ownerStep(id, func(_ context.Context, c *directory.Channel, _ bool) (*deny, error) {
		if c.Offer == nil {
			return &deny{http.StatusConflict, "no offer"}, nil
		}
		c.Offer = nil
		return nil, nil
	}))
}

func (h *handler) acceptHome(w http.ResponseWriter, r *http.Request, id token.Identity) {
	// The home counts for the receiver once accepted: count and write under
	// the lock of the creates.
	h.homesMu.Lock()
	defer h.homesMu.Unlock()
	h.writeHome(w, r, id, r.PathValue("name"), "home accepted", nil, h.receiverStep(id, func(ctx context.Context, c *directory.Channel, _ bool) (*deny, error) {
		if h.cfg.HomesPerPerson != 0 { // 0 turns making homes off, not taking one over
			if d, err := h.underLimit(ctx, id.Subject); d != nil || err != nil {
				return d, err
			}
		}
		c.Owner, c.Offer = id.Subject, nil
		c.Agents = c.Agents.WithoutMandate() // a new owner's home holds no mandate of the old one (ADR-029)
		if !slices.Contains(c.Members, id.Subject) {
			c.Members = append(c.Members, id.Subject)
			slices.Sort(c.Members)
		}
		return nil, nil
	}))
}

func (h *handler) declineHome(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.writeHome(w, r, id, r.PathValue("name"), "home offer declined", nil, h.receiverStep(id, func(_ context.Context, c *directory.Channel, _ bool) (*deny, error) {
		c.Offer = nil
		return nil, nil
	}))
}

// chatPeopleRow is what the page says of a home's Mattermost channel (#1192, RT-6.50 step 12), for
// a home bound to mattermost: State "in" (the caller is in it), "not_in" (Why says why) or
// "unknown" (the bridge reported nothing yet, or is of a release that does not report). For the
// owner Others lists the other people the bridge could not add; a member sees only their own row.
type chatPeopleRow struct {
	State  string          `json:"state"`
	Why    string          `json:"why,omitempty"`
	At     int64           `json:"at,omitempty"`
	Others []chatPeopleGap `json:"others,omitempty"`
}

// chatPeopleGap is one other person who is not in the channel: Sub when the directory knows who
// holds the anchor (the page names them by `names`), else Label, the anchor cut short; never empty.
type chatPeopleGap struct {
	Sub   string `json:"sub,omitempty"`
	Label string `json:"label,omitempty"`
	Why   string `json:"why"`
}

// memberChannels are the full records behind the caller's member rows (a member's row itself
// carries none of them).
func memberChannels(chs []directory.Channel, rows []memberHome) []directory.Channel {
	var out []directory.Channel
	for _, m := range rows {
		for _, c := range chs {
			if c.Name == m.Name {
				out = append(out, c)
			}
		}
	}
	return out
}

// ownerAnchors sets each member row's owner anchor. A row whose owner's identity cannot be read now
// goes without its anchor: the page then cannot name that owner in a follow record, and the rest of
// the list is still her list.
func (h *handler) ownerAnchors(ctx context.Context, member []memberHome) {
	for i := range member {
		member[i].OwnerAnchor, _ = h.anchorRaw(ctx, member[i].Owner)
	}
}

// addChatPeople puts `chat_people` into the list's answer, left out while no home has a row.
func (h *handler) addChatPeople(ctx context.Context, out map[string]any, sub string, owned, member []directory.Channel) error {
	rows, err := h.chatPeopleOf(ctx, sub, owned, member)
	if err == nil && len(rows) > 0 {
		out["chat_people"] = rows
	}
	return err
}

// chatPeopleOf is the row of every home of the caller that is bound to mattermost and not retired,
// by the home's name; a retired home's channel is archived, its people are not the page's concern.
func (h *handler) chatPeopleOf(ctx context.Context, sub string, owned, member []directory.Channel) (map[string]chatPeopleRow, error) {
	out := map[string]chatPeopleRow{}
	for _, c := range slices.Concat(owned, member) {
		if c.Bindings["mattermost"] == "" || c.Retired != nil {
			continue
		}
		row, err := h.chatPeopleRowOf(ctx, sub, c)
		if err != nil {
			return nil, err
		}
		out[c.Name] = row
	}
	return out, nil
}

// chatPeopleRowOf is one home's row for the person `sub`: "unknown" before the bridge reported,
// else whether `sub` is among the people it could not add, and for the owner all the others.
func (h *handler) chatPeopleRowOf(ctx context.Context, sub string, c directory.Channel) (chatPeopleRow, error) {
	rep, ok, err := h.store.ChatPeople(ctx, c.Name)
	if err != nil || !ok {
		return chatPeopleRow{State: "unknown"}, err
	}
	row := chatPeopleRow{State: "in", At: rep.At}
	for _, g := range rep.Gaps {
		switch {
		case g.Sub == sub:
			row.State, row.Why = "not_in", g.Why
		case c.Owner == sub:
			row.Others = append(row.Others, chatPeopleGap{Sub: g.Sub, Label: shortAnchor(g.Anchor), Why: g.Why})
		}
	}
	return row, nil
}

// shortAnchor cuts an anchor to its first 12 characters, with an ellipsis: what a page shows for
// a person it has no name for.
func shortAnchor(a string) string {
	if len(a) <= 12 {
		return a
	}
	return a[:12] + "…"
}

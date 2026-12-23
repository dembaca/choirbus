package admin

// A home's Keycloak groups (ADR-043 point 4, RT-6.61): the home's owner enters and removes them,
// only from the operator's allowed list, and so can an administrator (`authd dir group`), whose
// change names the home's owner, never the administrator, since a group counts only while the
// owner it was set under owns the home. A change goes over the group record's own revision.

import (
	"context"
	"errors"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/homegroups"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// groupViewDeadline bounds the reads of the groups' people in one answer of a home's groups (GET
// and PATCH): up to MaxHomeGroups groups are read one after another, and the console gives up
// after 10 s and then takes a change already saved for failed. Past it the rows not yet read say
// members_unread; the write is never undone.
const groupViewDeadline = 3 * time.Second

// noRealmNote is what a home's groups say without the realm client (ADR-043 point 7).
const noRealmNote = "group members not listed: the login service has no read right on the realm (CB_AUTH_REALM_CLIENT_ID)"

func (h *handler) groupRoutes(mux *http.ServeMux) {
	mux.HandleFunc("GET /v1/homes/{name}/groups", h.auth(anyPerson, h.ownerGetGroups))
	mux.HandleFunc("PATCH /v1/homes/{name}/groups", h.auth(anyPerson, h.ownerPatchGroups))
	mux.HandleFunc("GET /v1/admin/homes/{name}/groups", h.auth(adminOnly, h.adminGetGroups))
	mux.HandleFunc("PATCH /v1/admin/homes/{name}/groups", h.auth(adminOnly, h.adminPatchGroups))
}

// groupCall is who changes or reads a home's groups: the caller and whether on the admin route.
type groupCall struct {
	id    token.Identity
	admin bool
}

// groupsBody is a change: paths to add (or to confirm under the present owner) and to remove.
type groupsBody struct {
	Add    []string `json:"add"`
	Remove []string `json:"remove"`
}

// groupRow is one group of the home as its owner and the administrators see it.
type groupRow struct {
	Path  string    `json:"path"`
	Owner string    `json:"owner"`
	By    string    `json:"by"`
	At    time.Time `json:"at"`
	// Allowed: on the operator's list now. Counts: grants now (allowed, set under the present
	// owner, the home open). PreviousOwner: set under another owner, to be confirmed or removed.
	Allowed       bool     `json:"allowed"`
	Counts        bool     `json:"counts"`
	PreviousOwner bool     `json:"previous_owner,omitempty"`
	Members       []string `json:"members,omitempty"`
	MembersUnread bool     `json:"members_unread,omitempty"`
	// TooLarge: the group is past homegroups.MaxGroupMembers (#1432); MembersUnread is set with it
	// for a console that knows no too_large.
	TooLarge bool `json:"too_large,omitempty"`
}

// groupsView is a home's groups with what the operator allows to choose from.
type groupsView struct {
	Home          string     `json:"home"`
	State         string     `json:"state"`
	Groups        []groupRow `json:"groups"`
	Allowed       []string   `json:"allowed"`
	AllowedParent string     `json:"allowed_parent,omitempty"`
	MembersListed bool       `json:"members_listed"`
	// Unreadable: the record at the home's key is no group record (#247); it grants nothing, and a
	// change with its revision (the ETag) as If-Match replaces it.
	Unreadable bool   `json:"unreadable,omitempty"`
	Note       string `json:"note,omitempty"`
}

func (h *handler) ownerGetGroups(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.getGroups(w, r, groupCall{id: id})
}

func (h *handler) adminGetGroups(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.getGroups(w, r, groupCall{id: id, admin: true})
}

func (h *handler) ownerPatchGroups(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.patchGroups(w, r, groupCall{id: id})
}

func (h *handler) adminPatchGroups(w http.ResponseWriter, r *http.Request, id token.Identity) {
	h.patchGroups(w, r, groupCall{id: id, admin: true})
}

// groupHome reads the home: 404 to whoever does not see it, 403 to whoever sees it but does not
// own it (the owner's route); it answers and returns false then.
func (h *handler) groupHome(w http.ResponseWriter, r *http.Request, gc groupCall) (directory.Channel, bool) {
	c, _, ok, err := h.store.Channel(r.Context(), r.PathValue("name"))
	switch {
	case err != nil:
		h.storeError(w, err)
	case !ok || (!gc.admin && !h.sees(gc.id, c)):
		fail(w, http.StatusNotFound, "no such channel")
	case !gc.admin && (c.Owner == "" || c.Owner != gc.id.Subject):
		h.refuse(w, r, http.StatusForbidden, "only the home's owner keeps its groups", "not the home's owner", &gc.id)
	default:
		return c, true
	}
	return directory.Channel{}, false
}

func (h *handler) getGroups(w http.ResponseWriter, r *http.Request, gc groupCall) {
	c, ok := h.groupHome(w, r, gc)
	if !ok {
		return
	}
	rec, ok := h.readGroups(w, r, c.Name)
	if !ok {
		return
	}
	if rec.found {
		w.Header().Set("ETag", etag(rec.rev))
	}
	v := h.groupsView(r, c, rec.g)
	if rec.unreadable {
		v.Unreadable, v.Note = true, unreadableNote
	}
	reply(w, http.StatusOK, v)
}

// unreadableNote is what the view says of a group record that cannot be read.
const unreadableNote = "the home's group record is unreadable and grants nothing: authd dir group add or rm, or a change with its revision (the ETag) as If-Match, replaces it"

// groupsRead is a home's group record as read: an unreadable one is empty, found, at its revision.
type groupsRead struct {
	g          directory.HomeGroups
	rev        uint64
	found      bool
	unreadable bool
}

// readGroups reads the home's group record; any error but an unreadable record is answered, and
// false returned.
func (h *handler) readGroups(w http.ResponseWriter, r *http.Request, home string) (groupsRead, bool) {
	g, rev, found, err := h.store.HomeGroups(r.Context(), home)
	unreadable := errors.Is(err, directory.ErrUnreadableGroups)
	if err != nil && !unreadable {
		h.storeError(w, err)
		return groupsRead{}, false
	}
	return groupsRead{g: g, rev: rev, found: found, unreadable: unreadable}, true
}

// groupsView is the view of the record g of the home c, with each counting group's people where
// the realm can be read within groupViewDeadline.
func (h *handler) groupsView(r *http.Request, c directory.Channel, g directory.HomeGroups) groupsView {
	ctx, cancel := context.WithTimeout(r.Context(), groupViewDeadline)
	defer cancel()
	a := h.store.AllowedGroups()
	v := groupsView{Home: c.Name, State: groupState(c), Groups: []groupRow{}, Allowed: a.Listed(),
		AllowedParent: a.Parent(), MembersListed: h.store.ReadsGroupPeople()}
	if v.Allowed == nil {
		v.Allowed = []string{}
	}
	counting := g.Counting(c, a)
	for _, e := range g.Groups {
		row := groupRow{Path: e.Path, Owner: e.Owner, By: e.By, At: e.At, Allowed: a.Allows(e.Path),
			Counts: slices.Contains(counting, e.Path), PreviousOwner: e.Owner != c.Owner}
		h.rowMembers(ctx, &row)
		v.Groups = append(v.Groups, row)
	}
	if !v.MembersListed && len(g.Groups) > 0 {
		v.Note = noRealmNote
	}
	return v
}

// rowMembers adds a counting group's people, or says they could not be read (also once the
// answer's deadline has passed), and of a group past its bound that it is too large (#1432).
func (h *handler) rowMembers(ctx context.Context, row *groupRow) {
	if !row.Counts || !h.store.ReadsGroupPeople() {
		return
	}
	got, err := h.store.GroupAnchors(ctx, row.Path)
	if err != nil {
		h.cfg.Log.Warn("home group's people unread", "path", row.Path, "reason", err.Error())
		row.MembersUnread, row.TooLarge = true, errors.Is(err, homegroups.ErrGroupTooLarge)
		return
	}
	row.Members = got
}

// groupState is the home's state as the groups see it: "open", or why they grant nothing.
func groupState(c directory.Channel) string {
	switch {
	case c.Retired != nil:
		return "retired"
	case c.Halt != nil:
		return "halted"
	case c.Offer != nil:
		return "offered"
	case c.Owner == "":
		return "no owner"
	}
	return "open"
}

func (h *handler) patchGroups(w http.ResponseWriter, r *http.Request, gc groupCall) {
	c, ok := h.groupHome(w, r, gc)
	if !ok {
		return
	}
	if state := groupState(c); state != "open" {
		fail(w, http.StatusConflict, "the home's groups cannot change: "+state)
		return
	}
	var b groupsBody
	if !h.decode(w, r, &b) || !h.groupsBodyOK(w, b) {
		return
	}
	rec, ok := h.readGroups(w, r, c.Name)
	if !ok || !groupsPrecondition(w, r, rec.rev, rec.found) {
		return
	}
	h.writeGroups(w, r, gc, writeOf{c: c, g: rec.g, rev: rec.rev, b: b, replaced: rec.unreadable})
}

// writeOf is one change of a home's groups, as read.
type writeOf struct {
	c   directory.Channel
	g   directory.HomeGroups
	rev uint64
	b   groupsBody
	// replaced: the change replaces an unreadable record (as if it were empty).
	replaced bool
}

func (h *handler) writeGroups(w http.ResponseWriter, r *http.Request, gc groupCall, wo writeOf) {
	next := applyGroups(wo, gc.id.Subject, h.cfg.Now())
	if len(next.Groups) > directory.MaxHomeGroups {
		fail(w, http.StatusBadRequest, "too many groups")
		return
	}
	n, err := h.store.PutHomeGroups(r.Context(), next, wo.rev)
	if err != nil {
		h.storeError(w, err)
		return
	}
	h.logWrite(gc.id, "home groups changed", wo.c.Name, map[string]any{"add": wo.b.Add, "remove": wo.b.Remove,
		"owner": wo.c.Owner, "admin": gc.admin, "replaced_unreadable": wo.replaced})
	w.Header().Set("ETag", etag(n))
	v := h.groupsView(r, wo.c, next)
	if !v.MembersListed && len(wo.b.Add) > 0 {
		v.Note = noRealmNote // added all the same: the groups grant at each credential (ADR-043 point 7)
	}
	reply(w, http.StatusOK, v)
}

// groupsBodyOK checks a change before anything is read: something to do, every path a group path,
// every added one on the operator's list now, none both added and removed. 400 otherwise.
func (h *handler) groupsBodyOK(w http.ResponseWriter, b groupsBody) bool {
	if len(b.Add)+len(b.Remove) == 0 {
		fail(w, http.StatusBadRequest, "nothing to add or remove")
		return false
	}
	if msg := badGroupPath(slices.Concat(b.Add, b.Remove)); msg != "" {
		fail(w, http.StatusBadRequest, msg)
		return false
	}
	a := h.store.AllowedGroups()
	if i := slices.IndexFunc(b.Add, func(p string) bool { return !a.Allows(p) }); i >= 0 {
		fail(w, http.StatusBadRequest, "not an allowed group: "+b.Add[i]+"; nothing changed")
		return false
	}
	if i := slices.IndexFunc(b.Add, func(p string) bool { return slices.Contains(b.Remove, p) }); i >= 0 {
		fail(w, http.StatusBadRequest, "the call both adds and removes "+b.Add[i]+"; nothing changed")
		return false
	}
	return true
}

// badGroupPath says why the first path that is no group path is refused, "" when all are.
func badGroupPath(paths []string) string {
	for _, p := range paths {
		if err := homegroups.CheckPath(p); err != nil {
			return strings.TrimPrefix(err.Error(), homegroups.ErrPath.Error()+": ") + ": " + p
		}
	}
	return ""
}

// groupsPrecondition: over an existing record If-Match with its revision (428 without, 409 when
// stale); with none, no If-Match, and the record is only created. It answers and returns false.
func groupsPrecondition(w http.ResponseWriter, r *http.Request, have uint64, found bool) bool {
	ifMatch := r.Header.Get("If-Match")
	if ifMatch == "" {
		if found {
			fail(w, http.StatusPreconditionRequired, "If-Match required")
		}
		return !found
	}
	want, valid := parseRev(ifMatch)
	switch {
	case !valid:
		fail(w, http.StatusBadRequest, "If-Match must be a revision")
	case !found || want != have:
		fail(w, http.StatusConflict, "stale revision; read again")
	default:
		return true
	}
	return false
}

// applyGroups is the record after the change: the removed paths gone, each added one set under the
// home's present owner by who wrote it (kept as it is when already set under that owner). An
// administrator's change names the owner too, never the administrator (the reviewer's third build
// point): a group counts only while the owner it was set under owns the home.
func applyGroups(wo writeOf, by string, now time.Time) directory.HomeGroups {
	next := directory.HomeGroups{Name: wo.c.Name}
	for _, e := range wo.g.Groups {
		if !wo.touches(e.Path) {
			next.Groups = append(next.Groups, e)
		}
	}
	for _, p := range wo.b.Add {
		next.Groups = append(next.Groups, wo.added(p, by, now))
	}
	slices.SortFunc(next.Groups, func(a, b directory.HomeGroup) int { return strings.Compare(a.Path, b.Path) })
	next.Groups = slices.CompactFunc(next.Groups, func(a, b directory.HomeGroup) bool { return a.Path == b.Path })
	return next
}

// touches says whether the change removes or adds the path.
func (wo writeOf) touches(p string) bool {
	return slices.Contains(wo.b.Remove, p) || slices.Contains(wo.b.Add, p)
}

// added is the entry for an added path: the owner's own entry for it kept as it is, else a new one.
func (wo writeOf) added(p, by string, now time.Time) directory.HomeGroup {
	if i := slices.IndexFunc(wo.g.Groups, func(e directory.HomeGroup) bool { return e.Path == p && e.Owner == wo.c.Owner }); i >= 0 {
		return wo.g.Groups[i]
	}
	return directory.HomeGroup{Path: p, Owner: wo.c.Owner, By: by, At: now.UTC()}
}

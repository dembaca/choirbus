package admin

import (
	"errors"
	"net/http"
	"slices"
	"strings"

	"github.com/dembaca/choirbus/services/auth/internal/consumers"
	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// The console's read of a home's posts (#796, ADR-015's amendment of 2026-12-11, points 2 to 5).
// The console's server asks this route as the person, with the console client's token, naming
// its own login and what to read: a thread, an agent's latest posts in its home, or single
// posts behind the ids an ask names. Who may read is a member of the home and nothing wider —
// directly or through the token's groups, as the person's own list of homes grants (ADR-043
// point 5); an operator only as a member, a public home nobody's, a halted or retired home
// nobody's; the check runs at every read — a membership the directory no longer holds
// refuses the next read, and the one running ends with its consumer, within 10 s — while
// a Keycloak group the person left grants until the next token, for the claim was fixed
// at this token's issue; and between the check and the making lies no lock. Never a
// direct message: no filter of the read names one. The route
// never sees a post: the login service makes the consumer, the person's own credential
// reads the deliveries.

// readBody is what the console's server sends: its own login, the home and one of the three
// reads. Anything else is refused; unknown fields too (decode).
type readBody struct {
	Login  string   `json:"login"`
	Home   string   `json:"home"`
	Thread string   `json:"thread"` // the thread read: the root's post id, `n1:<home>:<seq>`
	Agent  string   `json:"agent"`  // the latest-posts read: the agent's name
	Start  uint64   `json:"start"`  // the thread read: the cursor the last page ended with (0: the root)
	Ids    []string `json:"ids"`    // the single-posts read: the ids an ask names
}

// The read's own rate (ADR-015 point 4): up to 30 reads at once, then 30 a minute per
// person — a bucket of 30, refilled at 0.5/s, and each replica of the service keeps
// its own.
const (
	readRatePerSec = 0.5
	readRateBurst  = 30
)

// postRead is `POST /v1/post-read`: check the person's membership of the home and their
// login, then let the consumers manager make the login's one short-lived read consumer.
func (h *handler) postRead(w http.ResponseWriter, r *http.Request, id token.Identity) {
	var b readBody
	if !h.decode(w, r, &b) {
		return
	}
	if h.cfg.Reads == nil || h.cfg.PersonPrefix == "" {
		fail(w, http.StatusNotImplemented, "the read of posts is not configured")
		return
	}
	if _, ok := h.readHome(w, r, id, b.Home); !ok {
		return
	}
	// the person's own name, from the identity of the verified token's sub and from nothing
	// else: the login service checks the login's own record against it.
	anchor, err := h.anchorRaw(r.Context(), id.Subject)
	if err != nil {
		h.storeError(w, err)
		return
	}
	if anchor == "" {
		h.refuse(w, r, http.StatusForbidden, "your login's anchor is not known yet", "no identity record", &id)
		return
	}
	want, bad := readWant(b)
	if bad != "" {
		fail(w, http.StatusBadRequest, bad)
		return
	}
	// per person up to 30 reads at once, then 30 a minute, and none of it makes a consumer (ADR-015 point 4)
	if ok, _ := h.allow(h.byRead, id.Subject, readRatePerSec, readRateBurst); !ok {
		h.refuse(w, r, http.StatusTooManyRequests, "too many reads", "reads per person", &id)
		return
	}
	made, err := h.cfg.Reads.EnsureRead(r.Context(), h.cfg.PersonPrefix+tildeOf(anchor), b.Login,
		consumers.Identity{Anchor: anchor, Sub: id.Subject}, want)
	switch {
	case errors.Is(err, consumers.ErrNoLogin):
		h.refuse(w, r, http.StatusForbidden, "the login is not live", "no live login of that person", &id)
	case errors.Is(err, consumers.ErrBadRead):
		fail(w, http.StatusBadRequest, "the read is not valid")
	case err != nil:
		fail(w, http.StatusServiceUnavailable, "the read could not be made")
	default:
		// a log line names home, kind, the count and the person, never a post's text (ADR-015 point 5)
		h.cfg.Log.Info("post read", "event", "post read", "sub", id.Subject, "owner", id.Owner,
			"home", b.Home, "kind", want.Kind, "pending", made.Pending)
		out := map[string]any{"v": 1, "read": made.Read, "deliver": made.Deliver, "pending": made.Pending}
		if want.Kind != consumers.ReadLatest {
			// the page's cursor is the thread's and the ids' own; an agent's latest posts
			// have none — the service made the search itself
			out["first"], out["last"] = made.First, made.Last
		} else {
			// whether the window began at the stream's own first message: a list short
			// of ten posts without it may be missing older ones, and the page says so
			out["beginning"] = made.Beginning
		}
		reply(w, http.StatusOK, out)
	}
}

// readHome checks the home a read names and the person's membership of it — the route's
// own check, on the directory, at every read. It answers ok false once it has answered
// the refusal itself.
func (h *handler) readHome(w http.ResponseWriter, r *http.Request, id token.Identity, home string) (directory.Channel, bool) {
	c, _, ok, err := h.store.Channel(r.Context(), home)
	if err != nil {
		h.storeError(w, err)
		return directory.Channel{}, false
	}
	if !ok {
		h.refuse(w, r, http.StatusNotFound, "no such home", "the home does not exist", &id)
		return directory.Channel{}, false
	}
	// A closed home grants nothing to anyone (directory.Channel.Closed), and reading is a
	// member's right only: an operator's is not wider, a public home is not open to read.
	if _, closed := c.Closed(); closed {
		h.refuse(w, r, http.StatusForbidden, "the home is closed", "a halted or retired home", &id)
		return directory.Channel{}, false
	}
	if c.Owner == id.Subject || slices.Contains(c.Members, id.Subject) {
		return c, true
	}
	// the homes the token's groups give, the same rule as the person's own list of
	// homes (ADR-043 point 5); a read that fails is an error, never a yes
	via, err := h.store.GroupHomes(r.Context(), []directory.Channel{c},
		directory.Who{Sub: id.Subject, Claim: id.HomeClaim})
	if err != nil {
		h.storeError(w, err)
		return directory.Channel{}, false
	}
	if len(via[home]) == 0 {
		h.refuse(w, r, http.StatusForbidden, "you are not a member of this home", "a member's read only", &id)
		return directory.Channel{}, false
	}
	return c, true
}

// readWant is the one read the body names, or why it names none. `start` is a thread read's
// cursor alone.
func readWant(b readBody) (consumers.ReadWant, string) {
	if b.Login == "" || b.Home == "" {
		return consumers.ReadWant{}, "a login and a home are required"
	}
	if b.Start != 0 && b.Thread == "" {
		return consumers.ReadWant{}, "start is a thread read's cursor"
	}
	named := 0
	for _, yes := range []bool{b.Thread != "", b.Agent != "", b.Ids != nil} {
		if yes {
			named++
		}
	}
	if named != 1 {
		return consumers.ReadWant{}, "name a thread, an agent or ids, one read at a time"
	}
	switch {
	case b.Thread != "":
		home, seq, ok := consumers.ParsePostId(b.Thread)
		if !ok || home != b.Home {
			return consumers.ReadWant{}, "the thread's id is not a post of this home"
		}
		return consumers.ReadWant{Kind: consumers.ReadThread, Home: b.Home, Root: seq, Start: b.Start}, ""
	case b.Agent != "":
		return consumers.ReadWant{Kind: consumers.ReadLatest, Home: b.Home, Agent: b.Agent}, ""
	default:
		return wantIds(b)
	}
}

// wantIds is the single-posts read of the ids an ask names: at most ReadMaxIds, every
// id a post of the home the read names, or why it names none.
func wantIds(b readBody) (consumers.ReadWant, string) {
	if len(b.Ids) == 0 || len(b.Ids) > consumers.ReadMaxIds {
		return consumers.ReadWant{}, "the ids are empty or too many"
	}
	want := consumers.ReadWant{Kind: consumers.ReadIds, Home: b.Home}
	for _, id := range b.Ids {
		home, seq, ok := consumers.ParsePostId(id)
		if !ok || home != b.Home {
			return consumers.ReadWant{}, "an id is not a post of this home"
		}
		want.Ids = append(want.Ids, seq)
	}
	return want, ""
}

// tildeOf is the anchor as the person's NATS name has it: "." becomes "~" (anchorToken).
func tildeOf(anchor string) string {
	return strings.ReplaceAll(anchor, ".", "~")
}

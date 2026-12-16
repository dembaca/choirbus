package admin

import (
	"context"
	"errors"
	"net/http"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/passkeys"
	"github.com/dembaca/choirbus/services/auth/internal/token"
)

// A person's own passkeys (ADR-024's amendment of 2026-12-15, RT-6.55 step 4). The routes take the
// console's token only; a change needs a login of the last ten minutes, a removal that and nothing
// more: it only takes away, so "remove a lost key" works also when every key is lost. The login
// service writes the key list record (callout.KeysRecord) after each change.

func (h *handler) keysRoutes(mux *http.ServeMux) {
	mux.HandleFunc("GET /v1/me/keys", h.auth(consolePerson, h.getKeys))
	mux.HandleFunc("PUT /v1/me/keys", h.auth(consolePerson, h.putKey))
	mux.HandleFunc("DELETE /v1/me/keys/{credential_id}", h.auth(consolePerson, h.deleteKey))
}

// keysView is a person's key list as the console reads it. Published is set after a change: whether
// the key list record was written at once (otherwise it follows at the next login or refresh).
type keysView struct {
	RPID      string                 `json:"rp_id"`
	Origin    string                 `json:"origin"`
	Keys      []directory.PersonKey  `json:"keys"`
	Removed   []directory.RemovedKey `json:"removed"`
	Published *bool                  `json:"published,omitempty"`
}

func viewOf(k directory.PersonKeys) keysView {
	v := keysView{RPID: k.RPID, Origin: k.Origin, Keys: k.Keys, Removed: k.Removed}
	if v.Keys == nil {
		v.Keys = []directory.PersonKey{}
	}
	if v.Removed == nil {
		v.Removed = []directory.RemovedKey{}
	}
	return v
}

func (h *handler) getKeys(w http.ResponseWriter, r *http.Request, id token.Identity) {
	cur, _, _, err := h.store.PersonKeys(r.Context(), id.Subject)
	if err != nil {
		h.storeError(w, err)
		return
	}
	v := viewOf(cur)
	if v.RPID == "" && v.Origin == "" { // before a first key: the pair a first key is made for, so the page asks for the right one
		v.RPID, v.Origin = h.cfg.Relying.RPID, h.cfg.Relying.Origin
	}
	reply(w, http.StatusOK, v)
}

type putKeyRequest struct {
	// Envelope is the canonical bytes of the envelope (signedobj.MakeEnvelope), base64url.
	Envelope string `json:"envelope"`
}

func (h *handler) putKey(w http.ResponseWriter, r *http.Request, id token.Identity) {
	var req putKeyRequest
	if h.cfg.Relying == (passkeys.Relying{}) {
		fail(w, http.StatusServiceUnavailable, "registering keys is off: the operator has not set CB_AUTH_CONSOLE_RP_ID and CB_AUTH_CONSOLE_ORIGIN")
		return
	}
	if !h.freshLogin(w, r, id) || !h.decode(w, r, &req) {
		return
	}
	h.changeKeys(w, r, id, func(cur directory.PersonKeys, anchor string, now time.Time) (directory.PersonKeys, error) {
		return passkeys.Register(h.cfg.Relying, cur, anchor, req.Envelope, now)
	})
}

func (h *handler) deleteKey(w http.ResponseWriter, r *http.Request, id token.Identity) {
	if !h.freshLogin(w, r, id) {
		return
	}
	cred := r.PathValue("credential_id")
	h.changeKeys(w, r, id, func(cur directory.PersonKeys, _ string, now time.Time) (directory.PersonKeys, error) {
		return passkeys.Remove(cur, cred, now)
	})
}

// freshLogin answers 403 and returns false unless the token's `auth_time` is of the last ten
// minutes (and at most a minute ahead of this clock). A token without `auth_time` never changes a
// key list: it fails closed, as the answer right does (RT-6.43 step 2).
func (h *handler) freshLogin(w http.ResponseWriter, r *http.Request, id token.Identity) bool {
	now := h.cfg.Now()
	switch {
	case id.AuthTime.IsZero():
		h.refuse(w, r, http.StatusForbidden, "your token does not say when you signed in: sign in again", "console token without auth_time", &id)
	case now.Sub(id.AuthTime) >= passkeys.LoginWindow || id.AuthTime.Sub(now) > time.Minute:
		h.refuse(w, r, http.StatusForbidden, "sign in again: your login is older than ten minutes", "console login not fresh", &id)
	default:
		return true
	}
	return false
}

// changeKeys reads the list, applies the change and writes it over the revision it read; the
// record follows. One change at a time (keysMu), and a write over a revision that moved answers 409.
func (h *handler) changeKeys(w http.ResponseWriter, r *http.Request, id token.Identity,
	apply func(directory.PersonKeys, string, time.Time) (directory.PersonKeys, error)) {
	ctx := r.Context()
	anchor, err := h.anchorRaw(ctx, id.Subject)
	if err != nil {
		h.storeError(w, err)
		return
	}
	if anchor == "" {
		fail(w, http.StatusConflict, "the directory knows no anchor for you yet: log an agent in once")
		return
	}
	next, ok := h.storeChange(w, ctx, id.Subject, anchor, apply)
	if !ok {
		return
	}
	published := h.publishKeys(r, id.Subject, anchor)
	out := viewOf(next)
	out.Published = &published
	reply(w, http.StatusOK, out)
}

// storeChange reads the list, applies the change and writes it over the revision it read, one at a
// time (keysMu); a write over a revision that moved answers 409. The lock is let go before the
// record is published: the compare-and-set on the revision covers a race, and no slow publish holds
// every person's changes. ok is false when the answer is already written.
func (h *handler) storeChange(w http.ResponseWriter, ctx context.Context, sub, anchor string,
	apply func(directory.PersonKeys, string, time.Time) (directory.PersonKeys, error)) (directory.PersonKeys, bool) {
	h.keysMu.Lock()
	defer h.keysMu.Unlock()
	cur, rev, _, err := h.store.PersonKeys(ctx, sub)
	if err != nil {
		h.storeError(w, err)
		return cur, false
	}
	cur.Sub = sub
	next, err := apply(cur, anchor, h.cfg.Now())
	var refusal *passkeys.Refusal
	switch {
	case errors.As(err, &refusal):
		h.cfg.Log.Info("key list change refused", "sub", sub, "rule", refusal.Rule)
		reply(w, refusal.Status, map[string]string{"error": refusal.Text, "rule": refusal.Rule})
		return cur, false
	case err != nil:
		h.storeError(w, err)
		return cur, false
	}
	if _, err := h.store.PutPersonKeys(ctx, next, rev); err != nil {
		if errors.Is(err, directory.ErrConflict) {
			fail(w, http.StatusConflict, "your keys changed meanwhile; read them again")
			return cur, false
		}
		h.storeError(w, err)
		return cur, false
	}
	return next, true
}

// keysPublishWait is how long the record's write after a change may take. A request's context has
// no deadline, and the record's flush and read-back on NATS refuse a context without one (#1146).
const keysPublishWait = 10 * time.Second

// publishKeys writes the key list record and says whether it was written; a failure only logs: the
// change is stored, and the record follows at the next login or refresh. The write outlives a
// browser that goes away: a removed key's record is the one that must not wait (#1146).
func (h *handler) publishKeys(r *http.Request, sub, anchor string) bool {
	if h.cfg.KeysChanged == nil {
		return false
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), keysPublishWait)
	defer cancel()
	skipped, err := h.cfg.KeysChanged(ctx, sub, anchor)
	if err != nil {
		h.cfg.Log.Warn("key list record failed", "sub", sub, "reason", err.Error())
	}
	return err == nil && skipped == ""
}

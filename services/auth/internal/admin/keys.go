package admin

import (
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
	reply(w, http.StatusOK, viewOf(cur))
}

type putKeyRequest struct {
	// Envelope is the canonical bytes of the envelope (signedobj.MakeEnvelope), base64url.
	Envelope string `json:"envelope"`
}

func (h *handler) putKey(w http.ResponseWriter, r *http.Request, id token.Identity) {
	var req putKeyRequest
	if !h.freshLogin(w, r, id) || !h.decode(w, r, &req) {
		return
	}
	h.changeKeys(w, r, id, func(cur directory.PersonKeys, anchor string, now time.Time) (directory.PersonKeys, error) {
		return passkeys.Register(cur, anchor, req.Envelope, now)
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
	h.keysMu.Lock()
	defer h.keysMu.Unlock()
	cur, rev, _, err := h.store.PersonKeys(ctx, id.Subject)
	if err != nil {
		h.storeError(w, err)
		return
	}
	cur.Sub = id.Subject
	next, err := apply(cur, anchor, h.cfg.Now())
	var refusal *passkeys.Refusal
	switch {
	case errors.As(err, &refusal):
		h.cfg.Log.Info("key list change refused", "sub", id.Subject, "rule", refusal.Rule)
		reply(w, refusal.Status, map[string]string{"error": refusal.Text, "rule": refusal.Rule})
		return
	case err != nil:
		h.storeError(w, err)
		return
	}
	if _, err := h.store.PutPersonKeys(ctx, next, rev); err != nil {
		if errors.Is(err, directory.ErrConflict) {
			fail(w, http.StatusConflict, "your keys changed meanwhile; read them again")
			return
		}
		h.storeError(w, err)
		return
	}
	published := h.publishKeys(r, id.Subject, anchor)
	out := viewOf(next)
	out.Published = &published
	reply(w, http.StatusOK, out)
}

// publishKeys writes the key list record and says whether it was written; a failure only logs: the
// change is stored, and the record follows at the next login or refresh.
func (h *handler) publishKeys(r *http.Request, sub, anchor string) bool {
	if h.cfg.KeysChanged == nil {
		return false
	}
	skipped, err := h.cfg.KeysChanged(r.Context(), sub, anchor)
	if err != nil {
		h.cfg.Log.Warn("key list record failed", "sub", sub, "reason", err.Error())
	}
	return err == nil && skipped == ""
}

// Package passkeys is the rule of a person's key list (RT-6.55 step 4): how a key gets into it and
// how it leaves. It is pure: it takes the list as it is, the person's anchor and the clock, and
// gives the new list or a refusal; the routes (admin) read and write the store around it.
//
// A key comes in with an envelope the console builds (signedobj): the person's first key with a
// `first-key` that only the new key signs (its proof of possession, bound to the person's anchor and
// to the relying party id and origin the key is made under), every further key with a `key-added`
// that a key already on the list signs and the new key signs too. So the list never holds a key
// that did not sign for itself, and, after the first, none that no older key of the person vouched
// for. A removed credential id is never taken in again.
package passkeys

import (
	"fmt"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/signedobj"
)

// LoginWindow is how fresh the person's login must be for a registration or a removal (the
// answer right's window, RT-6.43 step 2).
const LoginWindow = 10 * time.Minute

// Refusal says why a change is not taken: Status is the HTTP status (400 for what is malformed or
// does not verify, 404 for a key that is not there, 409 for what the list as it is does not allow).
type Refusal struct {
	Status int
	Rule   string
	Text   string
}

func (r *Refusal) Error() string { return r.Rule + ": " + r.Text }

func refuse(status int, rule, format string, a ...any) *Refusal {
	return &Refusal{Status: status, Rule: rule, Text: fmt.Sprintf(format, a...)}
}

func conflict(rule, format string, a ...any) *Refusal {
	return refuse(http.StatusConflict, rule, format, a...)
}

func malformed(err error) *Refusal {
	rule := signedobj.RuleOf(err)
	if rule == "" {
		rule = "request"
	}
	return refuse(http.StatusBadRequest, rule, "%v", err)
}

// Register takes the envelope's key into the list. anchor is the person's anchor as the
// directory's identity holds it (what the objects' `signer` and `anchor` must say).
func Register(rely Relying, cur directory.PersonKeys, anchor, envelope string, now time.Time) (directory.PersonKeys, error) {
	raw, err := signedobj.Unb64u(envelope)
	if err != nil {
		return cur, malformed(err)
	}
	env, err := signedobj.ParseEnvelope(raw)
	if err != nil {
		return cur, malformed(err)
	}
	if err := fresh(env.Object, now); err != nil {
		return cur, err
	}
	var next directory.PersonKeys
	if env.Object.Kind == "first-key" {
		next, err = registerFirst(rely, cur, anchor, env, now)
	} else {
		next, err = registerAdded(cur, anchor, envelope, env, now)
	}
	if err != nil {
		return cur, err
	}
	// the list's own bounds (a credential id of at most 255 bytes, the key's fields, the envelope's
	// size), so a record made of it fits the KEYS stream (RT-6.55 step 2)
	if err := next.Check(); err != nil {
		return cur, refuse(http.StatusBadRequest, "bounds", "%v", err)
	}
	return next, nil
}

// fresh holds an object to the clock: signed no later than now plus the skew, no earlier than the
// login window ago, not run out. A key a week-old object brought in would have no fresh gesture.
func fresh(o signedobj.Object, now time.Time) error {
	iat, exp := o.Int("iat"), o.Int("exp")
	switch {
	case iat > now.Unix()+signedobj.SkewSec:
		return refuse(http.StatusBadRequest, "iat-future", "signed in the future")
	case iat < now.Add(-LoginWindow).Unix():
		return refuse(http.StatusBadRequest, "stale", "signed more than %d minutes ago", int(LoginWindow/time.Minute))
	case exp <= now.Unix():
		return refuse(http.StatusBadRequest, "expired", "expired")
	}
	return nil
}

func registerFirst(rely Relying, cur directory.PersonKeys, anchor string, env signedobj.Envelope, now time.Time) (directory.PersonKeys, error) {
	o := env.Object
	if o.Str("anchor") != anchor {
		return cur, refuse(http.StatusBadRequest, "anchor", "the object names another person")
	}
	if len(cur.Keys) > 0 {
		return cur, conflict("has-keys", "you hold keys: a further key comes with a key-added that one of them signs")
	}
	rp, origin := o.Str("rp"), o.Str("origin")
	if rp != rely.RPID || origin != rely.Origin {
		return cur, refuse(http.StatusBadRequest, "relying-party", "the keys of this service are made for %s at %s", rely.RPID, rely.Origin)
	}
	if (cur.RPID != "" || cur.Origin != "") && (cur.RPID != rp || cur.Origin != origin) {
		return cur, conflict("relying-party", "your keys were made for %s at %s", cur.RPID, cur.Origin)
	}
	key, err := newKey(cur, o, now)
	if err != nil {
		return cur, err
	}
	if err := proof(env, "new_key_assertion", key, rp, origin); err != nil {
		return cur, err
	}
	cur.RPID, cur.Origin = rp, origin
	cur.Keys = append(slices.Clone(cur.Keys), key)
	return cur, nil
}

func registerAdded(cur directory.PersonKeys, anchor, envelope string, env signedobj.Envelope, now time.Time) (directory.PersonKeys, error) {
	o := env.Object
	if o.Str("signer") != anchor {
		return cur, refuse(http.StatusBadRequest, "signer", "the object names another person")
	}
	if len(cur.Keys) == 0 {
		return cur, conflict("no-key", "you hold no key to sign it: register the first one")
	}
	signer := slices.IndexFunc(cur.Keys, func(k directory.PersonKey) bool { return k.CredentialID == o.Str("signer_key") })
	if signer < 0 {
		return cur, conflict("signer-key", "the signing key is none of yours")
	}
	if len(cur.Keys) >= directory.MaxPersonKeys {
		return cur, conflict("keys", "a person has at most %d keys", directory.MaxPersonKeys)
	}
	key, err := newKey(cur, o, now)
	if err != nil {
		return cur, err
	}
	if err := proof(env, "assertion", cur.Keys[signer], cur.RPID, cur.Origin); err != nil {
		return cur, err
	}
	if err := proof(env, "new_key_assertion", key, cur.RPID, cur.Origin); err != nil {
		return cur, err
	}
	key.KeyAdded = envelope
	cur.Keys = append(slices.Clone(cur.Keys), key)
	return cur, nil
}

// newKey is the object's key as a list entry, once it is a credential the list does not hold and
// did not remove, and a public key that fits its algorithm.
func newKey(cur directory.PersonKeys, o signedobj.Object, now time.Time) (directory.PersonKey, error) {
	cred, pub, alg, label := o.Key()
	k := directory.PersonKey{CredentialID: cred, Alg: alg, PublicKey: pub, Label: label, Added: now.Unix()}
	if slices.ContainsFunc(cur.Keys, func(x directory.PersonKey) bool { return x.CredentialID == cred }) {
		return k, conflict("credential-taken", "this credential is already one of your keys")
	}
	if slices.ContainsFunc(cur.Removed, func(x directory.RemovedKey) bool { return x.CredentialID == cred }) {
		return k, conflict("removed", "this credential was removed and is never taken in again")
	}
	spki, err := signedobj.Unb64u(pub)
	if err == nil {
		_, err = signedobj.PublicKey(spki, alg)
	}
	if err != nil {
		return k, malformed(err)
	}
	return k, nil
}

// proof checks the envelope's assertion `name` against the key (its algorithm and public key are
// the list's, never the assertion's) over the object's bytes.
func proof(env signedobj.Envelope, name string, key directory.PersonKey, rpID, origin string) error {
	spki, err := signedobj.Unb64u(key.PublicKey)
	if err != nil {
		return malformed(err)
	}
	if err := signedobj.VerifyAssertion(spki, key.Alg, env.Proofs[name], env.Object.Raw, rpID, origin); err != nil {
		return refuse(http.StatusBadRequest, signedobj.RuleOf(err), "%s: %v", name, err)
	}
	return nil
}

var rpIDForm = regexp.MustCompile(`^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$`)

// Relying is the relying party id and origin the operator set for the console
// (CB_AUTH_CONSOLE_RP_ID, CB_AUTH_CONSOLE_ORIGIN): the only pair a first key may be made for, so a
// token's holder cannot name a site of their own (RT-6.55 step 4).
type Relying struct{ RPID, Origin string }

// CheckRelying holds the operator's pair to what a browser makes of it.
func CheckRelying(r Relying) error { return checkRelyingParty(r.RPID, r.Origin) }

// checkRelyingParty holds a first key's relying party id and origin to what a browser makes of
// them: an https origin (http only on localhost) of a host name that is the id or below it.
func checkRelyingParty(rpID, origin string) error {
	u, err := url.Parse(origin)
	if err != nil || !webOrigin(origin, u) {
		return refuse(http.StatusBadRequest, "origin", "the origin is no web origin")
	}
	switch {
	case u.Scheme != "https" && !(u.Scheme == "http" && u.Hostname() == "localhost"):
		return refuse(http.StatusBadRequest, "origin", "the origin is not https")
	case !rpIDForm.MatchString(rpID) || net.ParseIP(rpID) != nil:
		return refuse(http.StatusBadRequest, "rp", "the relying party id is no domain")
	case u.Hostname() != rpID && !strings.HasSuffix(u.Hostname(), "."+rpID):
		return refuse(http.StatusBadRequest, "rp", "the relying party id is not the origin's host or above it")
	}
	return nil
}

// webOrigin: scheme, host and port in lower case and nothing else, written as a browser writes it.
func webOrigin(origin string, u *url.URL) bool {
	return origin == strings.ToLower(origin) && u.User == nil && u.Opaque == "" && u.Path == "" &&
		u.RawQuery == "" && u.Fragment == "" && u.Scheme+"://"+u.Host == origin
}

// Remove takes the credential out of the list and notes its id as removed, the oldest notes going
// first beyond the bound. It needs no object: removing only takes away, so it works also when every
// key is lost (the route asks for a fresh login instead).
func Remove(cur directory.PersonKeys, credentialID string, now time.Time) (directory.PersonKeys, error) {
	i := slices.IndexFunc(cur.Keys, func(k directory.PersonKey) bool { return k.CredentialID == credentialID })
	if i < 0 {
		return cur, refuse(http.StatusNotFound, "no-key", "no such key")
	}
	cur.Keys = slices.Delete(slices.Clone(cur.Keys), i, i+1)
	removed := append(slices.Clone(cur.Removed), directory.RemovedKey{CredentialID: credentialID, At: now.Unix()})
	if over := len(removed) - directory.MaxRemovedKeys; over > 0 {
		removed = removed[over:]
	}
	cur.Removed = removed
	return cur, nil
}

package passkeys

// The rule of a person's key list (RT-6.55 step 4): a first key proves itself, a further one is
// vouched for by a key on the list, a removed credential never comes back.

import (
	"errors"
	"fmt"
	"net/http"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/signedobj"
	"github.com/dembaca/choirbus/services/auth/internal/signedobj/sigtest"
)

const (
	rp     = "console.example.org"
	origin = "https://console.example.org"
	anchor = "ann.k"
)

var now = time.Unix(1_800_000_000, 0)

func keyObject(k *sigtest.Key, label string) map[string]any {
	return map[string]any{"cred": k.CredID(), "pub": k.Public(), "alg": k.Alg, "label": label}
}

func times(iat int64, life int64) map[string]any {
	return map[string]any{"iat": iat, "exp": iat + life, "nonce": "AAECAwQFBgcICQoLDA0ODw"}
}

func merge(m map[string]any, more map[string]any) map[string]any {
	for k, v := range more {
		m[k] = v
	}
	return m
}

// firstKey is the envelope of a first key: the new key signs the object.
func firstKey(t *testing.T, k *sigtest.Key, who string, iat int64) string {
	t.Helper()
	obj := signedobj.Canonical(merge(map[string]any{"v": int64(1), "kind": "first-key", "anchor": who, "key": keyObject(k, "laptop"),
		"rp": rp, "origin": origin}, times(iat, 600)))
	return signedobj.B64u(signedobj.MakeEnvelope(obj, map[string]signedobj.Assertion{
		"new_key_assertion": k.Assert(t, rp, origin, obj)}))
}

// added is the envelope of a further key: signer signs and the new key signs.
func added(t *testing.T, signer, k *sigtest.Key, who string, iat int64) string {
	t.Helper()
	obj := signedobj.Canonical(merge(map[string]any{"v": int64(1), "kind": "key-added", "signer": who,
		"signer_key": signer.CredID(), "key": keyObject(k, "phone")}, times(iat, 3600)))
	return signedobj.B64u(signedobj.MakeEnvelope(obj, map[string]signedobj.Assertion{
		"assertion": signer.Assert(t, rp, origin, obj), "new_key_assertion": k.Assert(t, rp, origin, obj)}))
}

func status(err error) int {
	var r *Refusal
	if errors.As(err, &r) {
		return r.Status
	}
	return 0
}

func rule(err error) string {
	var r *Refusal
	if errors.As(err, &r) {
		return r.Rule
	}
	return ""
}

func TestAFirstKeyThenFurtherKeysOfEveryAlgorithm(t *testing.T) {
	first := sigtest.New(t, "ES256")
	list, err := Register(Relying{rp, origin}, directory.PersonKeys{Sub: "sub-ann"}, anchor, firstKey(t, first, anchor, now.Unix()), now)
	if err != nil {
		t.Fatal(err)
	}
	if list.RPID != rp || list.Origin != origin || len(list.Keys) != 1 || list.Keys[0].KeyAdded != "" ||
		list.Keys[0].CredentialID != first.CredID() || list.Keys[0].Added != now.Unix() {
		t.Fatalf("after the first key: %+v", list)
	}
	signer := first
	for _, alg := range []string{"EdDSA", "RS256"} {
		k := sigtest.New(t, alg)
		env := added(t, signer, k, anchor, now.Unix())
		if list, err = Register(Relying{rp, origin}, list, anchor, env, now); err != nil {
			t.Fatalf("%s: %v", alg, err)
		}
		if got := list.Keys[len(list.Keys)-1]; got.KeyAdded != env || got.Alg != alg {
			t.Fatalf("%s: %+v", alg, got)
		}
		signer = k // a key added later signs the next one
	}
	if err := list.Check(); err != nil || len(list.Keys) != 3 {
		t.Fatalf("the list: %v %+v", err, list)
	}
}

func TestAFirstKeyIsRefusedWhere(t *testing.T) {
	k := sigtest.New(t, "ES256")
	empty := directory.PersonKeys{Sub: "sub-ann"}
	other := sigtest.New(t, "EdDSA")
	for name, c := range map[string]struct {
		cur    directory.PersonKeys
		env    string
		status int
		rule   string
	}{
		"another person":    {empty, firstKey(t, k, "bob.k", now.Unix()), 400, "anchor"},
		"too old":           {empty, firstKey(t, k, anchor, now.Unix()-700), 400, "stale"},
		"in the future":     {empty, firstKey(t, k, anchor, now.Unix()+3600), 400, "iat-future"},
		"keys already held": {directory.PersonKeys{Sub: "sub-ann", RPID: rp, Origin: origin, Keys: []directory.PersonKey{{CredentialID: "x", Alg: "ES256", PublicKey: "y", Label: "l"}}}, firstKey(t, k, anchor, now.Unix()), 409, "has-keys"},
		"a removed id":      {directory.PersonKeys{Sub: "sub-ann", Removed: []directory.RemovedKey{{CredentialID: k.CredID(), At: 1}}}, firstKey(t, k, anchor, now.Unix()), 409, "removed"},
		"not an envelope":   {empty, "AAAA", 400, "json"},
		"not base64url":     {empty, "AA==", 400, "base64url"},
	} {
		if _, err := Register(Relying{rp, origin}, c.cur, anchor, c.env, now); status(err) != c.status || rule(err) != c.rule {
			t.Errorf("%s: %v (want %d %s)", name, err, c.status, c.rule)
		}
	}
	// a first key whose own assertion is by another key proves nothing
	obj := signedobj.Canonical(merge(map[string]any{"v": int64(1), "kind": "first-key", "anchor": anchor, "key": keyObject(k, "laptop"),
		"rp": rp, "origin": origin}, times(now.Unix(), 600)))
	env := signedobj.B64u(signedobj.MakeEnvelope(obj, map[string]signedobj.Assertion{"new_key_assertion": other.Assert(t, rp, origin, obj)}))
	if _, err := Register(Relying{rp, origin}, empty, anchor, env, now); rule(err) != "signature" {
		t.Errorf("an assertion by another key: %v", err)
	}
	// nor does one for another relying party
	env = signedobj.B64u(signedobj.MakeEnvelope(obj, map[string]signedobj.Assertion{"new_key_assertion": k.Assert(t, "evil.example.org", origin, obj)}))
	if _, err := Register(Relying{rp, origin}, empty, anchor, env, now); rule(err) != "rp-id" {
		t.Errorf("an assertion for another relying party: %v", err)
	}
}

func TestAFurtherKeyIsRefusedWhere(t *testing.T) {
	first := sigtest.New(t, "ES256")
	list, err := Register(Relying{rp, origin}, directory.PersonKeys{Sub: "sub-ann"}, anchor, firstKey(t, first, anchor, now.Unix()), now)
	if err != nil {
		t.Fatal(err)
	}
	k := sigtest.New(t, "EdDSA")
	stranger := sigtest.New(t, "ES256")
	for name, c := range map[string]struct {
		env    string
		status int
		rule   string
	}{
		"another person":              {added(t, first, k, "bob.k", now.Unix()), 400, "signer"},
		"signed by a key not listed":  {added(t, stranger, k, anchor, now.Unix()), 409, "signer-key"},
		"the credential already held": {added(t, first, first, anchor, now.Unix()), 409, "credential-taken"},
		"too old":                     {added(t, first, k, anchor, now.Unix()-700), 400, "stale"},
	} {
		if _, err := Register(Relying{rp, origin}, list, anchor, c.env, now); status(err) != c.status || rule(err) != c.rule {
			t.Errorf("%s: %v (want %d %s)", name, err, c.status, c.rule)
		}
	}
	// no key to sign it
	if _, err := Register(Relying{rp, origin}, directory.PersonKeys{Sub: "sub-ann"}, anchor, added(t, first, k, anchor, now.Unix()), now); rule(err) != "no-key" {
		t.Errorf("no key on the list: %v", err)
	}
	// the new key must sign too: a key-added the signer alone signed is no proof of possession
	obj := signedobj.Canonical(merge(map[string]any{"v": int64(1), "kind": "key-added", "signer": anchor,
		"signer_key": first.CredID(), "key": keyObject(k, "phone")}, times(now.Unix(), 3600)))
	env := signedobj.B64u(signedobj.MakeEnvelope(obj, map[string]signedobj.Assertion{
		"assertion": first.Assert(t, rp, origin, obj), "new_key_assertion": first.Assert(t, rp, origin, obj)}))
	if _, err := Register(Relying{rp, origin}, list, anchor, env, now); rule(err) != "signature" {
		t.Errorf("the new key did not sign: %v", err)
	}
	// the signer's assertion must be by the listed key, over the same bytes
	env = signedobj.B64u(signedobj.MakeEnvelope(obj, map[string]signedobj.Assertion{
		"assertion": stranger.Assert(t, rp, origin, obj), "new_key_assertion": k.Assert(t, rp, origin, obj)}))
	if _, err := Register(Relying{rp, origin}, list, anchor, env, now); rule(err) != "signature" {
		t.Errorf("the signer's assertion by another key: %v", err)
	}
	// the ninth key
	full := list
	for len(full.Keys) < directory.MaxPersonKeys {
		full.Keys = append(full.Keys, directory.PersonKey{CredentialID: "c" + string(rune('a'+len(full.Keys))), Alg: "ES256", PublicKey: "p", Label: "l"})
	}
	if _, err := Register(Relying{rp, origin}, full, anchor, added(t, first, k, anchor, now.Unix()), now); rule(err) != "keys" {
		t.Errorf("a ninth key: %v", err)
	}
}

func TestARemovedKeyIsNeverTakenInAgain(t *testing.T) {
	first, second := sigtest.New(t, "ES256"), sigtest.New(t, "EdDSA")
	list, _ := Register(Relying{rp, origin}, directory.PersonKeys{Sub: "sub-ann"}, anchor, firstKey(t, first, anchor, now.Unix()), now)
	envelope := added(t, first, second, anchor, now.Unix())
	list, err := Register(Relying{rp, origin}, list, anchor, envelope, now)
	if err != nil {
		t.Fatal(err)
	}
	list, err = Remove(list, second.CredID(), now.Add(time.Minute))
	if err != nil || len(list.Keys) != 1 || len(list.Removed) != 1 || list.Removed[0].At != now.Add(time.Minute).Unix() {
		t.Fatalf("after the removal: %+v %v", list, err)
	}
	// the very envelope that brought it in, and a fresh one, are refused
	for _, env := range []string{envelope, added(t, first, second, anchor, now.Unix())} {
		if _, err := Register(Relying{rp, origin}, list, anchor, env, now.Add(time.Minute)); status(err) != http.StatusConflict || rule(err) != "removed" {
			t.Errorf("a removed key again: %v", err)
		}
	}
	if _, err := Remove(list, second.CredID(), now); status(err) != http.StatusNotFound {
		t.Errorf("a key removed twice: %v", err)
	}
	// every key may go: the list stays, empty, with its notes
	list, err = Remove(list, first.CredID(), now)
	if err != nil || len(list.Keys) != 0 || len(list.Removed) != 2 || list.Check() != nil {
		t.Fatalf("every key removed: %+v %v", list, err)
	}
	// and a new first key, a credential not removed, may follow, for the same relying party
	again := sigtest.New(t, "ES256")
	if list, err = Register(Relying{rp, origin}, list, anchor, firstKey(t, again, anchor, now.Unix()), now); err != nil || len(list.Keys) != 1 {
		t.Fatalf("a new first key: %+v %v", list, err)
	}
}

func TestTheRemovedNotesKeepTheirBound(t *testing.T) {
	cur := directory.PersonKeys{Sub: "sub-ann", Keys: []directory.PersonKey{{CredentialID: "live", Alg: "ES256", PublicKey: "p", Label: "l"}}}
	for i := range directory.MaxRemovedKeys {
		cur.Removed = append(cur.Removed, directory.RemovedKey{CredentialID: fmt.Sprintf("old%d", i), At: int64(i)})
	}
	cur, err := Remove(cur, "live", now)
	if err != nil || len(cur.Removed) != directory.MaxRemovedKeys || cur.Removed[len(cur.Removed)-1].CredentialID != "live" ||
		cur.Removed[0].At != 1 || cur.Check() != nil {
		t.Fatalf("the oldest note goes first: %d %v", len(cur.Removed), err)
	}
}

func TestARelyingPartyIsAWebOrigin(t *testing.T) {
	for _, ok := range [][2]string{{rp, origin}, {"example.org", "https://console.example.org"}, {"localhost", "http://localhost:8443"}, {"console.example.org", "https://console.example.org:8443"}} {
		if err := checkRelyingParty(ok[0], ok[1]); err != nil {
			t.Errorf("%v: %v", ok, err)
		}
	}
	for _, bad := range [][2]string{
		{rp, "http://console.example.org"}, {rp, "https://console.example.org/"}, {rp, "https://console.example.org/x"},
		{rp, "https://user@console.example.org"}, {"console.example.org", "https://example.org"}, {"ample.org", "https://console.example.org"},
		{"Console.example.org", "https://console.example.org"}, {"10.0.0.1", "https://10.0.0.1"}, {"", origin},
		{rp, "https://Console.example.org"}, {rp, "ftp://console.example.org"}, {rp, "https://console.example.org?x=1"},
	} {
		if err := checkRelyingParty(bad[0], bad[1]); err == nil {
			t.Errorf("%v accepted", bad)
		}
	}
}

// A list with no live key takes the operator's pair as it stands now: a console that moved to
// another domain does not lock out a person who removed every key.
func TestAFirstKeyAfterTheLastWasRemovedTakesTheOperatorsPairOfNow(t *testing.T) {
	old := directory.PersonKeys{Sub: "sub-ann", RPID: "old.example.org", Origin: "https://old.example.org"}
	k := sigtest.New(t, "ES256")
	list, err := Register(Relying{rp, origin}, old, anchor, firstKey(t, k, anchor, now.Unix()), now)
	if err != nil || list.RPID != rp || list.Origin != origin || len(list.Keys) != 1 {
		t.Fatalf("%+v %v", list, err)
	}
}

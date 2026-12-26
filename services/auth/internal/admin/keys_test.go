package admin

// A person's own passkeys (RT-6.55 step 4): who may change the list, what the routes check before
// they write and that the record follows.

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/passkeys"
	"github.com/dembaca/choirbus/services/auth/internal/signedobj"
	"github.com/dembaca/choirbus/services/auth/internal/signedobj/sigtest"
	"github.com/dembaca/choirbus/services/auth/internal/testrealm"
)

const (
	keysRP     = "console.example.org"
	keysOrigin = "https://console.example.org"
)

type keysEnv struct {
	*homesEnv
	anchor    string
	published []string
	failWith  error
}

func setupKeys(t *testing.T) *keysEnv {
	return setupKeysFor(t, passkeys.Relying{RPID: keysRP, Origin: keysOrigin})
}

func setupKeysFor(t *testing.T, rely passkeys.Relying) *keysEnv {
	t.Helper()
	k := &keysEnv{}
	k.homesEnv = setupHomes(t, Config{Relying: rely, KeysChanged: func(c context.Context, sub, anchor string) (string, error) {
		// As the record's flush and read-back on NATS do (#1146): a context without a deadline is refused.
		if _, ok := c.Deadline(); !ok {
			return "", errors.New("nats: context requires a deadline")
		}
		k.published = append(k.published, sub+"/"+anchor)
		return "", k.failWith
	}})
	id, _, ok, err := k.store.Identity(ctx(t), "sub-alice")
	if err != nil || !ok {
		t.Fatal(ok, err)
	}
	k.anchor = id.Anchor
	return k
}

// login is a token of the console's client whose login was `age` ago.
func (e *keysEnv) login(owner string, age time.Duration) string {
	return e.realm.Token(owner, func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["realm_access"] = map[string]any{"roles": []string{"offline_access"}}
		c["groups"] = []string{"other", testrealm.MemberGroup}
		c["auth_time"] = e.now.Add(-age).Unix()
	})
}

func (e *keysEnv) envelope(t *testing.T, kind string, extra map[string]any, signer, k *sigtest.Key) string {
	t.Helper()
	obj := map[string]any{"v": int64(1), "kind": kind, "key": map[string]any{"cred": k.CredID(), "pub": k.Public(), "alg": k.Alg, "label": "d"},
		"iat": e.now.Unix(), "exp": e.now.Unix() + 600, "nonce": "AAECAwQFBgcICQoLDA0ODw"}
	for n, v := range extra {
		obj[n] = v
	}
	raw := signedobj.Canonical(obj)
	proofs := map[string]signedobj.Assertion{"new_key_assertion": k.Assert(t, keysRP, keysOrigin, raw)}
	if signer != nil {
		proofs["assertion"] = signer.Assert(t, keysRP, keysOrigin, raw)
	}
	return signedobj.B64u(signedobj.MakeEnvelope(raw, proofs))
}

func (e *keysEnv) first(t *testing.T, k *sigtest.Key) string {
	return e.envelope(t, "first-key", map[string]any{"anchor": e.anchor, "rp": keysRP, "origin": keysOrigin}, nil, k)
}

func (e *keysEnv) further(t *testing.T, signer, k *sigtest.Key) string {
	return e.envelope(t, "key-added", map[string]any{"signer": e.anchor, "signer_key": signer.CredID()}, signer, k)
}

func (e *keysEnv) put(t *testing.T, tok, envelope string, code int) string {
	t.Helper()
	return e.send(t, "PUT", "/v1/me/keys", tok, `{"envelope":"`+envelope+`"}`, code)
}

func TestAPersonRegistersAndRemovesKeysAndTheRecordFollows(t *testing.T) {
	e := setupKeys(t)
	tok := e.login("alice", time.Minute)
	if out := e.send(t, "GET", "/v1/me/keys", tok, "", 200); !strings.Contains(out, `"keys":[]`) || !strings.Contains(out, `"removed":[]`) ||
		!strings.Contains(out, `"rp_id":"`+keysRP+`"`) || !strings.Contains(out, `"origin":"`+keysOrigin+`"`) { // the operator's pair before a first key
		t.Fatalf("a person with no list: %s", out)
	}
	one, two := sigtest.New(t, "ES256"), sigtest.New(t, "EdDSA")
	out := e.put(t, tok, e.first(t, one), 200)
	var view keysView
	if err := json.Unmarshal([]byte(out), &view); err != nil || len(view.Keys) != 1 || view.RPID != keysRP || view.Published == nil || !*view.Published {
		t.Fatalf("after the first key: %s (%v)", out, err)
	}
	e.put(t, tok, e.further(t, one, two), 200)
	list, _, ok, err := e.store.PersonKeys(ctx(t), "sub-alice")
	if err != nil || !ok || len(list.Keys) != 2 || list.Keys[1].KeyAdded == "" || list.Keys[0].KeyAdded != "" {
		t.Fatalf("stored: %+v %v", list, err)
	}
	e.send(t, "DELETE", "/v1/me/keys/"+two.CredID(), tok, "", 200)
	e.put(t, tok, e.further(t, one, two), 409) // never again
	e.send(t, "DELETE", "/v1/me/keys/"+two.CredID(), tok, "", 404)
	if got := strings.Join(e.published, " "); got != strings.Repeat("sub-alice/"+e.anchor+" ", 2)+"sub-alice/"+e.anchor {
		t.Fatalf("the record was written after each change: %q", got)
	}
	if out := e.send(t, "GET", "/v1/me/keys", tok, "", 200); !strings.Contains(out, two.CredID()) || strings.Count(out, `"credential_id"`) != 2 {
		t.Fatalf("the list names the live key and the removed id: %s", out)
	}
}

func TestAFailedRecordWriteLeavesTheChangeAndSaysSo(t *testing.T) {
	e := setupKeys(t)
	e.failWith = context.DeadlineExceeded
	out := e.put(t, e.login("alice", 0), e.first(t, sigtest.New(t, "ES256")), 200)
	if !strings.Contains(out, `"published":false`) {
		t.Fatalf("the answer says the record is not written: %s", out)
	}
	if list, _, ok, _ := e.store.PersonKeys(ctx(t), "sub-alice"); !ok || len(list.Keys) != 1 {
		t.Fatalf("the key is stored: %+v", list)
	}
}

// Only the console's token, and only a fresh login, changes a list; the bus client's token (the
// one an agent's host holds) changes nothing.
func TestNoAgentsTokenAndNoStaleLoginChangesAKeyList(t *testing.T) {
	e := setupKeys(t)
	k := e.first(t, sigtest.New(t, "ES256"))
	agent := e.realm.Token("alice", func(c jwt.MapClaims) { c["auth_time"] = e.now.Unix() }) // the bus client's token
	body := `{"envelope":"` + k + `"}`
	for _, c := range []struct{ method, path string }{{"GET", "/v1/me/keys"}, {"PUT", "/v1/me/keys"}, {"DELETE", "/v1/me/keys/x"}} {
		if code, out, _ := e.do(t, c.method, c.path, agent, body); code != http.StatusForbidden {
			t.Errorf("%s %s with the bus client's token: HTTP %d %s", c.method, c.path, code, out)
		}
		if code, _, _ := e.do(t, c.method, c.path, "", body); code != http.StatusUnauthorized {
			t.Errorf("%s %s without a token: HTTP %d", c.method, c.path, code)
		}
	}
	noTime := e.realm.Token("alice", func(c jwt.MapClaims) {
		c["azp"], c["aud"] = consoleClient, []string{consoleClient, "account"}
		c["realm_access"] = map[string]any{"roles": []string{"offline_access"}}
	})
	// a login of 11 minutes ago, one that says no time and one from the future
	for _, tok := range []string{e.login("alice", 11*time.Minute), noTime, e.login("alice", -5*time.Minute)} {
		e.put(t, tok, k, 403)
		e.send(t, "DELETE", "/v1/me/keys/x", tok, "", 403)
	}
	e.send(t, "GET", "/v1/me/keys", e.login("alice", 11*time.Minute), "", 200) // reading needs no fresh login
	if list, _, ok, _ := e.store.PersonKeys(ctx(t), "sub-alice"); ok {
		t.Fatalf("a list was written: %+v", list)
	}
}

func TestAKeyListIsOnePersonsOwn(t *testing.T) {
	e := setupKeys(t)
	k := sigtest.New(t, "ES256")
	e.put(t, e.login("alice", 0), e.first(t, k), 200)
	// bob cannot take alice's credential or her anchor, and sees her list nowhere
	e.put(t, e.login("bob", 0), e.first(t, k), 400) // the object names alice's anchor
	if out := e.send(t, "GET", "/v1/me/keys", e.login("bob", 0), "", 200); strings.Contains(out, k.CredID()) {
		t.Fatalf("bob reads alice's list: %s", out)
	}
	e.send(t, "DELETE", "/v1/me/keys/"+k.CredID(), e.login("bob", 0), "", 404)
	if list, _, _, _ := e.store.PersonKeys(ctx(t), "sub-alice"); len(list.Keys) != 1 {
		t.Fatalf("alice's list: %+v", list)
	}
}

func TestAKeyChangeNeedsAnAnchorAndAStrictBody(t *testing.T) {
	e := setupKeys(t)
	tok := e.login("alice", 0)
	e.send(t, "PUT", "/v1/me/keys", tok, `{"envelope":"AA","extra":1}`, 400)
	e.send(t, "PUT", "/v1/me/keys", tok, `{"envelope":"not base64url!"}`, 400)
	e.send(t, "PUT", "/v1/me/keys", tok, `{}`, 400)
	if len(e.published) != 0 {
		t.Fatalf("a record was written for a refused change: %v", e.published)
	}
}

// Without the operator's relying party id and origin no key is registered, and reading and removing
// still work (RT-6.55 step 4).
func TestRegisteringNeedsTheOperatorsRelyingParty(t *testing.T) {
	e := setupKeysFor(t, passkeys.Relying{})
	tok := e.login("alice", 0)
	if out := e.put(t, tok, e.first(t, sigtest.New(t, "ES256")), 503); !strings.Contains(out, "CB_AUTH_CONSOLE_RP_ID") {
		t.Fatalf("the answer names the settings: %s", out)
	}
	e.send(t, "GET", "/v1/me/keys", tok, "", 200)
	e.send(t, "DELETE", "/v1/me/keys/x", tok, "", 404)
}

// Two first keys at once: one is taken, the other meets a list that has a key (409), and the list
// holds one key only.
func TestTwoFirstKeysAtOnceTakeOne(t *testing.T) {
	e := setupKeys(t)
	tok := e.login("alice", 0)
	a, b := e.first(t, sigtest.New(t, "ES256")), e.first(t, sigtest.New(t, "EdDSA"))
	codes := make(chan int, 2)
	for _, env := range []string{a, b} {
		go func() {
			code, _, _ := e.do(t, "PUT", "/v1/me/keys", tok, `{"envelope":"`+env+`"}`)
			codes <- code
		}()
	}
	got := []int{<-codes, <-codes}
	if !(got[0] == 200 && got[1] == 409 || got[0] == 409 && got[1] == 200) {
		t.Fatalf("two first keys at once: %v", got)
	}
	if list, _, _, _ := e.store.PersonKeys(ctx(t), "sub-alice"); len(list.Keys) != 1 {
		t.Fatalf("the list: %+v", list)
	}
}

// After every key is removed, a new first key is for the operator's relying party and origin only,
// whatever the object says; a removed key does not sign a further key in.
func TestAfterTheLastKeyGoesOnlyTheOperatorsRelyingPartyTakesAFirstKey(t *testing.T) {
	e := setupKeys(t)
	tok := e.login("alice", 0)
	one, two := sigtest.New(t, "ES256"), sigtest.New(t, "EdDSA")
	e.put(t, tok, e.first(t, one), 200)
	e.put(t, tok, e.further(t, one, two), 200)
	// a key removed while another is left signs nothing, and its credential is never taken in again
	e.send(t, "DELETE", "/v1/me/keys/"+two.CredID(), tok, "", 200)
	e.put(t, tok, e.further(t, two, sigtest.New(t, "ES256")), 409)
	e.put(t, tok, e.further(t, one, two), 409)
	e.send(t, "DELETE", "/v1/me/keys/"+one.CredID(), tok, "", 200)
	// the list stays without a key, so the login service never says "never" of this person (#1494)
	if kept, err := e.store.KeyListKept(ctx(t), directory.Identity{Sub: "sub-alice", Anchor: e.anchor}); err != nil || !kept {
		t.Fatalf("after the last key: kept %v, %v", kept, err)
	}
	// a key removed signs nothing: no key is left to sign for a further one
	e.put(t, tok, e.further(t, two, sigtest.New(t, "ES256")), 409)
	// an own site: the object's relying party is not the operator's
	evil := sigtest.New(t, "ES256")
	obj := signedobj.Canonical(map[string]any{"v": int64(1), "kind": "first-key", "anchor": e.anchor, "rp": "evil.example.net", "origin": "https://evil.example.net",
		"key": map[string]any{"cred": evil.CredID(), "pub": evil.Public(), "alg": evil.Alg, "label": "d"}, "iat": e.now.Unix(), "exp": e.now.Unix() + 600, "nonce": "AAECAwQFBgcICQoLDA0ODw"})
	env := signedobj.B64u(signedobj.MakeEnvelope(obj, map[string]signedobj.Assertion{"new_key_assertion": evil.Assert(t, "evil.example.net", "https://evil.example.net", obj)}))
	if out := e.put(t, tok, env, 400); !strings.Contains(out, `"rule":"relying-party"`) {
		t.Fatalf("an own site: %s", out)
	}
	// the operator's own pair works again
	e.put(t, tok, e.first(t, sigtest.New(t, "ES256")), 200)
}

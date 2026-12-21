package passkeys

// The keys the console's own code makes (#1117, ADR-022 point 3, RT-6.55 steps 4 and 5): a first-key and a
// key-added built by console/web/src/trust/build.ts with a software authenticator (softPasskey.ts), stored
// in the shared vector tests/vectors/signed-approval.json (`keys`) and taken in here at the vector's own clock.

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/dembaca/choirbus/services/auth/internal/directory"
	"github.com/dembaca/choirbus/services/auth/internal/signedobj"
)

type keyVector struct {
	RPID     string `json:"rp_id"`
	Origin   string `json:"origin"`
	Anchor   string `json:"anchor"`
	Now      int64  `json:"now"`
	FirstKey string `json:"first_key"`
	KeyAdded string `json:"key_added"`
}

func loadKeyVector(t *testing.T) keyVector {
	t.Helper()
	raw, err := os.ReadFile("../../../../tests/vectors/signed-approval.json")
	if err != nil {
		t.Fatal(err)
	}
	var f struct {
		Keys keyVector `json:"keys"`
	}
	if err := json.Unmarshal(raw, &f); err != nil {
		t.Fatal(err)
	}
	if f.Keys.FirstKey == "" {
		t.Fatal("the vector has no first_key")
	}
	if f.Keys.KeyAdded == "" {
		t.Fatal("the vector has no key_added")
	}
	return f.Keys
}

func TestTheKeysTheConsoleMakesAreTakenIn(t *testing.T) {
	v := loadKeyVector(t)
	at := time.Unix(v.Now, 0)
	rely := Relying{v.RPID, v.Origin}
	list, err := Register(rely, directory.PersonKeys{Sub: "sub-ann"}, v.Anchor, v.FirstKey, at)
	if err != nil {
		t.Fatalf("the first key: %v", err)
	}
	checkFirst(t, list, v)
	list, err = Register(rely, list, v.Anchor, v.KeyAdded, at)
	if err != nil {
		t.Fatalf("the added key: %v", err)
	}
	checkAdded(t, list, v)
}

// checkFirst holds the list after the first key to the vector's relying party and one ES256 key.
func checkFirst(t *testing.T, list directory.PersonKeys, v keyVector) {
	t.Helper()
	if len(list.Keys) != 1 {
		t.Fatalf("after the first key: %d keys", len(list.Keys))
	}
	if list.RPID != v.RPID || list.Origin != v.Origin {
		t.Fatalf("the relying party: %s at %s", list.RPID, list.Origin)
	}
	if list.Keys[0].Alg != "ES256" {
		t.Fatalf("the algorithm: %s", list.Keys[0].Alg)
	}
}

// checkAdded holds the list after the added key to two keys, the second with its key-added.
func checkAdded(t *testing.T, list directory.PersonKeys, v keyVector) {
	t.Helper()
	if err := list.Check(); err != nil {
		t.Fatal(err)
	}
	if len(list.Keys) != 2 {
		t.Fatalf("after the added key: %d keys", len(list.Keys))
	}
	if list.Keys[1].KeyAdded != v.KeyAdded {
		t.Fatal("the added key does not carry its key-added")
	}
}

func TestTheConsolesKeysAreRefusedWhenChanged(t *testing.T) {
	v := loadKeyVector(t)
	at := time.Unix(v.Now, 0)
	rely := Relying{v.RPID, v.Origin}
	empty := directory.PersonKeys{Sub: "sub-ann"}
	// another person's anchor, another relying party, and a day later (the login window has run out)
	if _, err := Register(rely, empty, "bob.k", v.FirstKey, at); rule(err) != "anchor" {
		t.Fatalf("another anchor: %v", err)
	}
	if _, err := Register(Relying{"other.example.org", v.Origin}, empty, v.Anchor, v.FirstKey, at); rule(err) != "relying-party" {
		t.Fatalf("another relying party: %v", err)
	}
	if _, err := Register(rely, empty, v.Anchor, v.FirstKey, at.Add(24*time.Hour)); rule(err) != "stale" {
		t.Fatalf("a day later: %v", err)
	}
	// one byte of the envelope's signature changed: the proof no longer verifies
	raw, err := signedobj.Unb64u(v.FirstKey)
	if err != nil {
		t.Fatal(err)
	}
	env, err := signedobj.ParseEnvelope(raw)
	if err != nil {
		t.Fatal(err)
	}
	sig := env.Proofs["new_key_assertion"].Signature
	was, now := signedobj.B64u(sig), signedobj.B64u(append([]byte{sig[0] ^ 1}, sig[1:]...))
	if !strings.Contains(string(raw), was) {
		t.Fatal("the signature is not found in the decoded envelope")
	}
	bad := signedobj.B64u([]byte(strings.Replace(string(raw), was, now, 1)))
	if _, err := Register(rely, empty, v.Anchor, bad, at); rule(err) != "signature" {
		t.Fatal("a changed signature is taken in")
	}
}

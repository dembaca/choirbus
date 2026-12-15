// Package sigtest is a software passkey for tests: it makes keys of the three algorithms and
// signs assertions as an authenticator with user verification does. It is imported by tests only.
package sigtest

import (
	"crypto"
	"crypto/ecdsa"
	"crypto/ed25519"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"crypto/x509"
	"encoding/json"
	"testing"

	"github.com/dembaca/choirbus/services/auth/internal/signedobj"
)

// Key is a passkey: a credential id, the algorithm and the private key.
type Key struct {
	Cred []byte
	Alg  string
	SPKI []byte
	priv crypto.Signer
}

// New makes a key of alg (ES256, EdDSA or RS256).
func New(t testing.TB, alg string) *Key {
	t.Helper()
	var priv crypto.Signer
	var err error
	switch alg {
	case "ES256":
		priv, err = ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	case "EdDSA":
		_, priv, err = ed25519.GenerateKey(rand.Reader)
	case "RS256":
		priv, err = rsa.GenerateKey(rand.Reader, 2048)
	default:
		t.Fatalf("sigtest: no algorithm %q", alg)
	}
	if err != nil {
		t.Fatal(err)
	}
	spki, err := x509.MarshalPKIXPublicKey(priv.Public())
	if err != nil {
		t.Fatal(err)
	}
	cred := make([]byte, 16)
	_, _ = rand.Read(cred)
	return &Key{Cred: cred, Alg: alg, SPKI: spki, priv: priv}
}

// CredID is the credential id as the records hold it.
func (k *Key) CredID() string { return signedobj.B64u(k.Cred) }

// Public is the SPKI as the records hold it.
func (k *Key) Public() string { return signedobj.B64u(k.SPKI) }

// Assert signs `challengeBytes` for the relying party id and the origin, with presence and user
// verification, as a passkey's `navigator.credentials.get` answers.
func (k *Key) Assert(t testing.TB, rpID, origin string, challengeBytes []byte) signedobj.Assertion {
	t.Helper()
	return k.AssertWith(t, rpID, origin, challengeBytes, 0x05)
}

// AssertWith is Assert with the flags of the authenticator data given.
func (k *Key) AssertWith(t testing.TB, rpID, origin string, challengeBytes []byte, flags byte) signedobj.Assertion {
	t.Helper()
	rp := sha256.Sum256([]byte(rpID))
	ad := append(rp[:len(rp):len(rp)], flags, 0, 0, 0, 1)
	sum := sha256.Sum256(challengeBytes)
	cd, err := json.Marshal(map[string]any{"type": "webauthn.get", "challenge": signedobj.B64u(sum[:]),
		"origin": origin, "crossOrigin": false})
	if err != nil {
		t.Fatal(err)
	}
	cdHash := sha256.Sum256(cd)
	signed := append(append([]byte{}, ad...), cdHash[:]...)
	var sig []byte
	switch k.Alg {
	case "ES256", "RS256":
		h := sha256.Sum256(signed)
		opts := crypto.SignerOpts(crypto.SHA256)
		sig, err = k.priv.Sign(rand.Reader, h[:], opts)
	default:
		sig, err = k.priv.Sign(rand.Reader, signed, crypto.Hash(0))
	}
	if err != nil {
		t.Fatal(err)
	}
	return signedobj.Assertion{AuthenticatorData: ad, ClientDataJSON: cd, Signature: sig}
}

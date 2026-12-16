package signedobj

import (
	"crypto"
	"crypto/ecdsa"
	"crypto/ed25519"
	"crypto/elliptic"
	"crypto/rsa"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/x509"
	"slices"
)

const (
	flagUP = 0x01 // user presence
	flagUV = 0x04 // user verification
)

// PublicKey is the key of an SPKI for an algorithm: ES256 on P-256, EdDSA on Ed25519, RS256 on
// an RSA key of at least 2048 bits (signedobj.py's _public_key). Any other pairing is a "key".
func PublicKey(spki []byte, alg string) (any, error) {
	if !slices.Contains(Algs, alg) {
		return nil, refuse("key", "the key is not one for %s", alg)
	}
	key, err := x509.ParsePKIXPublicKey(spki)
	if err != nil {
		return nil, refuse("key", "the public key is not SPKI")
	}
	switch k := key.(type) {
	case *ecdsa.PublicKey:
		if alg == "ES256" && k.Curve == elliptic.P256() {
			return k, nil
		}
	case ed25519.PublicKey:
		if alg == "EdDSA" {
			return k, nil
		}
	case *rsa.PublicKey:
		if alg == "RS256" && k.N.BitLen() >= 2048 {
			return k, nil
		}
	}
	return nil, refuse("key", "the key is not one for %s", alg)
}

// VerifyAssertion checks a WebAuthn assertion over challengeBytes (the canonical bytes of an
// object) against the key a person registered (ADR-022 point 5, step 5): `alg` is the key's, never
// the assertion's.
//
//   - clientDataJSON.type is webauthn.get and crossOrigin is false or missing;
//   - the origin is the registered one and the challenge equals base64url(SHA-256(bytes));
//   - the authenticator data starts with SHA-256 of the registered relying party id, with the flags
//     for presence and for user verification;
//   - the signature verifies over authenticator data || SHA-256(clientDataJSON): ES256 as the DER
//     form WebAuthn gives (a raw r||s is refused), EdDSA, RS256 (PKCS#1 v1.5).
//
// The signature counter is not relied on: synced passkeys report none. The error is an *Error
// with the rule word the shared vectors name.
func VerifyAssertion(public []byte, alg string, a Assertion, challengeBytes []byte, rpID, origin string) error {
	key, err := PublicKey(public, alg)
	if err != nil {
		return err
	}
	if err := checkClientData(a.ClientDataJSON, challengeBytes, origin); err != nil {
		return err
	}
	ad := a.AuthenticatorData
	if len(ad) < 37 {
		return refuse("auth-data", "the authenticator data is too short")
	}
	rpHash := sha256.Sum256([]byte(rpID))
	if subtle.ConstantTimeCompare(ad[:32], rpHash[:]) != 1 {
		return refuse("rp-id", "signed for another relying party")
	}
	if ad[32]&flagUP == 0 {
		return refuse("presence", "no presence of the person")
	}
	if ad[32]&flagUV == 0 {
		return refuse("user-verification", "no user verification")
	}
	cd := sha256.Sum256(a.ClientDataJSON)
	signed := append(slices.Clone(ad), cd[:]...)
	if !signatureOK(key, alg, signed, a.Signature) {
		return refuse("signature", "the passkey's signature does not verify")
	}
	return nil
}

func checkClientData(raw, challengeBytes []byte, origin string) error {
	v, err := load(raw, MaxObjectBytes, true)
	client, ok := v.(map[string]any)
	if err != nil || !ok {
		return refuse("client-data", "clientDataJSON does not decode")
	}
	if client["type"] != "webauthn.get" {
		return refuse("client-type", "the type is not webauthn.get")
	}
	if cross, present := client["crossOrigin"]; present && cross != nil && cross != false {
		return refuse("cross-origin", "signed in a cross-origin frame")
	}
	if client["origin"] != origin {
		return refuse("origin", "not the registered origin")
	}
	sum := sha256.Sum256(challengeBytes)
	if client["challenge"] != B64u(sum[:]) {
		return refuse("challenge", "another wording was signed")
	}
	return nil
}

func signatureOK(key any, alg string, signed, sig []byte) bool {
	switch k := key.(type) {
	case *ecdsa.PublicKey:
		h := sha256.Sum256(signed)
		return alg == "ES256" && ecdsa.VerifyASN1(k, h[:], sig)
	case ed25519.PublicKey:
		return ed25519.Verify(k, signed, sig)
	case *rsa.PublicKey:
		h := sha256.Sum256(signed)
		return rsa.VerifyPKCS1v15(k, crypto.SHA256, h[:], sig) == nil
	}
	return false
}

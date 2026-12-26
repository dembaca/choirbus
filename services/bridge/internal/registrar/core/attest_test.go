package core

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"testing"
	"time"
)

// The public interop seed 0x00..0x1f; not a credential.
func vectorSeed() []byte {
	s := make([]byte, 32)
	for i := range s {
		s[i] = byte(i)
	}
	return s
}

const (
	vectorKid     = "Vkdap1RjR0wChd9d"
	vectorHeader  = `{"alg":"EdDSA","typ":"mm-agent-attestation+jwt","kid":"Vkdap1RjR0wChd9d"}`
	vectorPayload = `{"bot_id":"abcdefghijklmnopqrstuvwxyz","username":"agent-test-abc123","responsible":"alice","trusted":["alice","bob"],"kind":"session","via":"enrollment","iat":1798761600,"exp":1801353600}`
)

func vectorClaims() AttestClaims {
	return AttestClaims{BotID: "abcdefghijklmnopqrstuvwxyz", Username: "agent-test-abc123", Responsible: "alice",
		Trusted: []string{"alice", "bob"}, Kind: "session", Via: ViaEnrollment, Iat: 1798761600, Exp: 1801353600}
}

func TestAttestationInteropVector(t *testing.T) {
	a, err := NewAttestor(vectorSeed(), 30*24*time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	if a.Kid() != vectorKid {
		t.Fatalf("kid %q", a.Kid())
	}
	pb, err := json.Marshal(vectorClaims())
	if err != nil || string(pb) != vectorPayload {
		t.Fatalf("payload:\n got  %s\n want %s", pb, vectorPayload)
	}
	tok, err := a.SignExact(vectorClaims())
	if err != nil {
		t.Fatal(err)
	}
	want := b64.EncodeToString([]byte(vectorHeader)) + "." + b64.EncodeToString([]byte(vectorPayload))
	if len(tok) <= len(want) || tok[:len(want)] != want {
		t.Fatal("header or payload segment differs from the vector")
	}
	sum := sha256.Sum256([]byte(tok))
	if got := hex.EncodeToString(sum[:])[:16]; got != "ac363c6df26b252b" {
		t.Fatalf("token hash prefix %s", got)
	}
	pub := ed25519.NewKeyFromSeed(vectorSeed()).Public().(ed25519.PublicKey)
	c, err := VerifyAttestation(tok, pub, time.Unix(1798761600, 0))
	if err != nil || c.Via != ViaEnrollment || c.Responsible != "alice" {
		t.Fatalf("verify: %v", err)
	}
	if _, err := VerifyAttestation(tok, pub, time.Unix(1801353600, 0)); err == nil {
		t.Fatal("expired token accepted")
	}
	bad := []byte(tok)
	bad[len(bad)-3] ^= 1
	if _, err := VerifyAttestation(string(bad), pub, time.Unix(1798761600, 0)); err == nil {
		t.Fatal("tampered token accepted")
	}
}

func TestParseSeedFormats(t *testing.T) {
	seed := vectorSeed()
	for _, in := range []string{
		b64.EncodeToString(seed),
		b64.EncodeToString(seed) + "=",
		" " + b64.EncodeToString(seed) + "\n",
		"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
	} {
		if got, err := ParseSeed(in); err != nil || string(got) != string(seed) {
			t.Fatalf("%q: %v", in, err)
		}
	}
	for _, in := range []string{"", "!!!", "AAEC"} {
		if _, err := ParseSeed(in); err == nil {
			t.Fatalf("%q accepted", in)
		}
	}
}

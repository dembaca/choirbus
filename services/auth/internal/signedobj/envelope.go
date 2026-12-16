package signedobj

import "slices"

// Assertion is a passkey's assertion as the console sends it: the three byte strings of
// `AuthenticatorAssertionResponse`, each base64url without padding in the envelope.
type Assertion struct {
	AuthenticatorData []byte
	ClientDataJSON    []byte
	Signature         []byte
}

// Envelope is what the console sends and the key list record keeps for a key after the first:
// the object's canonical bytes and the assertions beside it (pinning.make_envelope).
type Envelope struct {
	Object Object
	Proofs map[string]Assertion
	Raw    []byte // the envelope's own canonical bytes
}

// proofs are the assertions each kind carries, exactly: `assertion` is by the signer key (an older
// key of the person), `new_key_assertion` by the key the object brings in, both over the object's bytes.
var proofs = map[string][]string{
	"key-added": {"assertion", "new_key_assertion"},
	"first-key": {"new_key_assertion"},
}

var assertionFields = []string{"authenticator_data", "client_data_json", "signature"}

// ParseEnvelope is the envelope of its canonical bytes: its object parsed (strictly, canonical) and
// its proofs' shape checked, exactly the keys its kind needs. No signature is checked here.
func ParseEnvelope(raw []byte) (Envelope, error) {
	v, err := Loads(raw, MaxObjectBytes)
	if err != nil {
		return Envelope{}, err
	}
	env, ok := v.(map[string]any)
	if !ok || len(env) != 4 || env["kind"] != "envelope" || env["v"] != int64(V) {
		return Envelope{}, refuse("envelope", "not an envelope of v 1")
	}
	if string(Canonical(v)) != string(raw) {
		return Envelope{}, refuse("not-canonical", "the bytes are not the canonical ones")
	}
	objText, _ := env["object"].(string)
	objRaw, err := Unb64u(objText)
	if err != nil {
		return Envelope{}, err
	}
	obj, err := Parse(objRaw)
	if err != nil {
		return Envelope{}, err
	}
	given, ok := env["proofs"].(map[string]any)
	want := proofs[obj.Kind]
	if !ok || len(given) != len(want) {
		return Envelope{}, refuse("proof", "a %s carries exactly %v", obj.Kind, want)
	}
	out := Envelope{Object: obj, Proofs: map[string]Assertion{}, Raw: raw}
	for _, name := range want {
		a, err := parseAssertion(given[name])
		if err != nil {
			return Envelope{}, err
		}
		out.Proofs[name] = a
	}
	return out, nil
}

func parseAssertion(v any) (Assertion, error) {
	m, ok := v.(map[string]any)
	if !ok || len(m) != len(assertionFields) {
		return Assertion{}, refuse("proof", "an assertion has authenticator_data, client_data_json and signature")
	}
	var parts [3][]byte
	for i, f := range assertionFields {
		s, ok := m[f].(string)
		if !ok {
			return Assertion{}, refuse("proof", "an assertion has authenticator_data, client_data_json and signature")
		}
		b, err := Unb64u(s)
		if err != nil {
			return Assertion{}, err
		}
		parts[i] = b
	}
	return Assertion{AuthenticatorData: parts[0], ClientDataJSON: parts[1], Signature: parts[2]}, nil
}

// MakeEnvelope is the canonical bytes of an envelope: what the console builds and the tests make.
func MakeEnvelope(object []byte, proofs map[string]Assertion) []byte {
	ps := map[string]any{}
	for name, a := range proofs {
		ps[name] = map[string]any{"authenticator_data": B64u(a.AuthenticatorData),
			"client_data_json": B64u(a.ClientDataJSON), "signature": B64u(a.Signature)}
	}
	return Canonical(map[string]any{"v": int64(V), "kind": "envelope", "object": B64u(object), "proofs": ps})
}

// ProofNames are the proofs a kind carries.
func ProofNames(kind string) []string { return slices.Clone(proofs[kind]) }

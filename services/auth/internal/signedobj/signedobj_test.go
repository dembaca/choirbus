package signedobj

// The shared vectors (tests/vectors/signed-approval.json, the Python and TypeScript twins read the
// same file): the same bytes are accepted or refused with the same rule word (RT-6.55 step 4,
// RT-6.52 steps 1 to 5).

import (
	"encoding/json"
	"os"
	"regexp"
	"testing"
)

type vectors struct {
	Base64URL []struct {
		Text     string `json:"text"`
		Hex      string `json:"hex"`
		Accepted bool   `json:"accepted"`
	} `json:"base64url"`
	Canonical []struct {
		Why      string          `json:"why"`
		Value    json.RawMessage `json:"value"`
		Bytes    string          `json:"bytes"`
		Accepted bool            `json:"accepted"`
	} `json:"canonical"`
	Objects []struct {
		Why   string `json:"why"`
		Kind  string `json:"kind"`
		Bytes string `json:"bytes"`
	} `json:"objects"`
	BadObjects []struct {
		Why  string `json:"why"`
		Rule string `json:"rule"`
		Raw  string `json:"raw"`
	} `json:"bad_objects"`
	Assertions []struct {
		Why               string `json:"why"`
		Alg               string `json:"alg"`
		Public            string `json:"public"`
		AuthenticatorData string `json:"authenticator_data"`
		ClientDataJSON    string `json:"client_data_json"`
		Signature         string `json:"signature"`
		ChallengeBytes    string `json:"challenge_bytes"`
		RPID              string `json:"rp_id"`
		Origin            string `json:"origin"`
		Rule              string `json:"rule"`
	} `json:"assertions"`
}

func load1(t *testing.T) vectors {
	t.Helper()
	raw, err := os.ReadFile("../../../../tests/vectors/signed-approval.json")
	if err != nil {
		t.Fatal(err)
	}
	var v vectors
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	return v
}

func TestBase64urlVectors(t *testing.T) {
	for _, c := range load1(t).Base64URL {
		_, err := Unb64u(c.Text)
		if (err == nil) != c.Accepted {
			t.Errorf("%q: accepted %v, want %v (%v)", c.Text, err == nil, c.Accepted, err)
		}
	}
}

func TestCanonicalVectors(t *testing.T) {
	for _, c := range load1(t).Canonical {
		if !c.Accepted {
			continue
		}
		v, err := Loads(c.Value, 1<<20)
		if err != nil {
			t.Errorf("%s: %v", c.Why, err)
			continue
		}
		if got := string(Canonical(v)); got != c.Bytes {
			t.Errorf("%s: %s, want %s", c.Why, got, c.Bytes)
		}
	}
}

// The kinds this package reads are accepted when they are valid; every other kind of the vectors is
// outside it and answers "kind", which is no weaker.
func TestObjectVectors(t *testing.T) {
	for _, o := range load1(t).Objects {
		_, err := Parse([]byte(o.Bytes))
		switch {
		case o.Kind == "key-added" && err != nil:
			t.Errorf("%s: %v", o.Why, err)
		case o.Kind != "key-added" && RuleOf(err) != "kind":
			t.Errorf("%s: a kind of another reader: %v", o.Why, err)
		}
	}
}

// Every bad object is refused, with the rule word the vectors name, as far as the object is of a
// kind this package reads (or of none: the generic rules); one of another kind is refused too.
func TestBadObjectVectors(t *testing.T) {
	foreign := regexp.MustCompile(`"kind":\s*"(owner-key|key-removed|follow|chat-approvals|foreign-requests|pattern|mandate)"`)
	for _, o := range load1(t).BadObjects {
		_, err := Parse([]byte(o.Raw))
		if err == nil {
			t.Errorf("%s: accepted", o.Why)
			continue
		}
		if other := foreign.MatchString(o.Raw); !other && RuleOf(err) != o.Rule {
			t.Errorf("%s: rule %q, want %q (%v)", o.Why, RuleOf(err), o.Rule, err)
		}
	}
}

func TestAssertionVectors(t *testing.T) {
	for _, a := range load1(t).Assertions {
		pub, e1 := Unb64u(a.Public)
		ad, e2 := Unb64u(a.AuthenticatorData)
		cd, e3 := Unb64u(a.ClientDataJSON)
		sig, e4 := Unb64u(a.Signature)
		ch, e5 := Unb64u(a.ChallengeBytes)
		for _, e := range []error{e1, e2, e3, e4, e5} {
			if e != nil {
				t.Fatalf("%s: %v", a.Why, e)
			}
		}
		err := VerifyAssertion(pub, a.Alg, Assertion{AuthenticatorData: ad, ClientDataJSON: cd, Signature: sig}, ch, a.RPID, a.Origin)
		got := "ok"
		if err != nil {
			got = RuleOf(err)
		}
		if got != a.Rule {
			t.Errorf("%s: %q (%v), want %q", a.Why, got, err, a.Rule)
		}
	}
}

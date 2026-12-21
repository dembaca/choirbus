package presence

import (
	"testing"
)

// claimSubject is what ClaimSubject answers, to compare as one value.
type claimSubject struct {
	channel, name string
	ok            bool
}

func TestClaimSubject(t *testing.T) {
	ch, name, ok := ClaimSubject("presence.crown.home.agent-a")
	if got := (claimSubject{ch, name, ok}); got != (claimSubject{"home", "agent-a", true}) {
		t.Fatalf("got %+v", got)
	}
	for _, s := range []string{"presence.crown.home", "presence.crown.home.a.b", "presence.alice.agent-a",
		"presence.crown.Home.a", "presence.crown.home.-a", "presence.crown..a", "x.crown.home.a"} {
		if _, _, ok := ClaimSubject(s); ok {
			t.Errorf("%q accepted", s)
		}
	}
}

func TestDecodeClaim(t *testing.T) {
	if c, err := DecodeClaim([]byte(`{"v":1}`)); err != nil || c != (Claim{}) {
		t.Fatal(c, err)
	}
	for _, b := range []string{`not json`, `null`, `[1]`, `"x"`, `3`, ``} {
		if _, err := DecodeClaim([]byte(b)); err == nil {
			t.Errorf("%q accepted", b)
		}
	}
}

// RT-6.38 step 12 (#597), as natsbus.decode_claim: take and to are read; a
// take that is not true, or a to that is no agent's name, reads as absent and
// never refuses the claim.
func TestDecodeClaimTakeAndTo(t *testing.T) {
	for body, want := range map[string]Claim{
		`{"v":1,"take":true,"to":"agent-b"}`: {Take: true, To: "agent-b"},
		`{"v":1,"take":true}`:                {Take: true},
		`{"v":1,"to":"agent-b"}`:             {To: "agent-b"},
		`{"v":1,"take":"true","to":"-bad"}`:  {},
		`{"v":1,"take":1,"to":5}`:            {},
		`{"v":1,"take":false,"to":""}`:       {},
		`{"v":1,"to":"agent b"}`:             {},
		`{"v":1,"to":"agent-b\n"}`:           {},
		// natsbus.agent_ok: no reserved name, no person prefix, in any case
		`{"v":1,"take":true,"to":"member"}`: {Take: true},
		`{"v":1,"to":"Crown"}`:              {},
		`{"v":1,"to":"console-metrics"}`:    {},
		`{"v":1,"to":"person-alice"}`:       {},
		`{"v":1,"to":"PERSON-alice"}`:       {},
		`{"v":1,"to":"members"}`:            {To: "members"},
		`{"v":1,"to":"persons"}`:            {To: "persons"},
	} {
		if got, err := DecodeClaim([]byte(body)); err != nil || got != want {
			t.Errorf("%s: %+v %v, want %+v", body, got, err, want)
		}
	}
}
